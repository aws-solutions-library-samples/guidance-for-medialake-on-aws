/**
 * S3 read/write helpers used by the JS node middleware.
 *
 * Mirrors the Python S3Helpers (node_middleware/s3_helpers.py): all writes
 * performed through this class MUST land under the execution-scoped prefix
 *
 *     executions/{tenant_id}/{pipeline_id}/{execution_id}/
 *
 * The invariant is enforced in software so a buggy handler
 * cannot escape its tenant boundary even on an S3 bucket whose policy would
 * permit it. A write outside the scope throws PrefixViolationError — a
 * NodeContractError subclass, so it classifies as a non-retryable contract
 * violation on both runtimes.
 *
 * Every write also stamps the current correlation id into the S3 object's
 * user-metadata, matching the Python behavior.
 *
 * The AWS SDK is loaded lazily and only on the default (non-injected) client
 * path — the layer has no local node_modules; @aws-sdk/client-s3 is provided
 * by the Lambda runtime. Tests inject a plain S3Transport object.
 */

import * as redaction from "./redaction.ts";
import { NodeContractError } from "./errors.ts";
import { refuseIfAbandoned } from "./run_context.ts";

/** S3 user-metadata key used to stamp the correlation id (lower-cased, as S3 returns it). */
export const CORRELATION_METADATA_KEY = "x-correlation-id";

/**
 * Raised when an S3 write is attempted outside the execution prefix.
 *
 * Extends NodeContractError so classification (and SFN matching) treats a
 * prefix escape as a non-retryable contract violation, matching the Python
 * middleware's PrefixViolationError → NodeContractError mapping.
 */
export class PrefixViolationError extends NodeContractError {
    readonly bucket: string;
    readonly key: string;
    readonly expectedPrefix: string;

    constructor(opts: { bucket: string; key: string; expectedPrefix: string }) {
        super(
            `S3 write outside execution prefix: s3://${opts.bucket}/${opts.key} ` +
                `(expected prefix '${opts.expectedPrefix}')`,
        );
        this.name = "PrefixViolationError"; // Explicit — still classifies as NodeContractError
        this.bucket = opts.bucket;
        this.key = opts.key;
        this.expectedPrefix = opts.expectedPrefix;
    }
}

/**
 * Split an `s3://bucket/key` URI into `{bucket, key}`.
 * The key has any leading slashes stripped. Throws on malformed URIs.
 */
export function parseS3Uri(uri: string): { bucket: string; key: string } {
    let parsed: URL;
    try {
        parsed = new URL(uri);
    } catch {
        throw new Error(`Not an s3:// URI: ${JSON.stringify(uri)}`);
    }
    if (parsed.protocol !== "s3:") {
        throw new Error(`Not an s3:// URI: ${JSON.stringify(uri)}`);
    }
    const bucket = parsed.host;
    if (!bucket) {
        throw new Error(`S3 URI missing bucket: ${JSON.stringify(uri)}`);
    }
    const key = decodeURIComponent(parsed.pathname).replace(/^\/+/, "");
    return { bucket, key };
}

export interface PutObjectParams {
    bucket: string;
    key: string;
    body: Uint8Array;
    contentType: string;
    metadata: Record<string, string>;
}

export interface CopyObjectParams {
    sourceBucket: string;
    sourceKey: string;
    bucket: string;
    key: string;
    contentType?: string;
    metadata: Record<string, string>;
}

/**
 * Minimal S3 transport used by S3Helpers. Injectable for tests; the default
 * implementation wraps @aws-sdk/client-s3 (present in the Lambda runtime).
 */
export interface S3Transport {
    putObject(params: PutObjectParams): Promise<void>;
    /**
     * Returns the raw object body.
     *
     * Bytes rather than a string is deliberate: media nodes read images and
     * video through this same primitive, and a UTF-8 decode on the way through
     * would corrupt them. `getJson` decodes on top of this.
     */
    getObject(params: { bucket: string; key: string }): Promise<Uint8Array>;
    /**
     * Server-side copy. Used to publish staged essence to its managed
     * destination without pulling the bytes back through the Lambda.
     */
    copyObject(params: CopyObjectParams): Promise<void>;
}

let defaultTransport: S3Transport | undefined;

/**
 * Override the S3 transport for every `S3Helpers` that was not given one
 * explicitly (tests / conformance suites). Pass undefined to restore the
 * SDK-backed transport.
 *
 * This exists because the middleware constructs its own `S3Helpers` inside
 * `nodeHandler`, so a test driving the real wrapper has no constructor to
 * inject through. One process-wide seam, matching `setEventTransport`.
 */
/** Error names/codes meaning "the object is not there" — and nothing else. */
const MISSING_OBJECT_CODES: ReadonlySet<string> = new Set(["NoSuchKey", "NotFound", "404"]);

/**
 * True when `err` says the object does not exist, and only then. Peer of Python's
 * `s3_helpers.is_missing_object`.
 *
 * The middleware reads documents that may legitimately be absent (a downstream
 * node's own `input.json`, an upstream that wrote nothing). Treating EVERY read
 * failure as "absent" turned AccessDenied, throttling and a wrong prefix into an
 * empty input, and the node then succeeded having processed nothing.
 */
export function isMissingObject(err: unknown): boolean {
    if (err === null || typeof err !== "object") return false;
    const e = err as { name?: unknown; Code?: unknown; code?: unknown };
    for (const candidate of [e.name, e.Code, e.code]) {
        if (typeof candidate === "string" && MISSING_OBJECT_CODES.has(candidate)) return true;
    }
    return false;
}

export function setS3Transport(transport: S3Transport | undefined): void {
    defaultTransport = transport;
}

/** Default transport backed by @aws-sdk/client-s3, created lazily. */
async function createSdkTransport(): Promise<S3Transport> {
    const { S3Client, PutObjectCommand, GetObjectCommand, CopyObjectCommand } = await import(
        "@aws-sdk/client-s3"
    );
    const client = new S3Client({});
    return {
        async putObject(params: PutObjectParams): Promise<void> {
            await client.send(
                new PutObjectCommand({
                    Bucket: params.bucket,
                    Key: params.key,
                    Body: params.body,
                    ContentType: params.contentType,
                    Metadata: params.metadata,
                }),
            );
        },
        async getObject(params: { bucket: string; key: string }): Promise<Uint8Array> {
            const resp = await client.send(
                new GetObjectCommand({ Bucket: params.bucket, Key: params.key }),
            );
            return resp.Body.transformToByteArray();
        },
        async copyObject(params: CopyObjectParams): Promise<void> {
            await client.send(
                new CopyObjectCommand({
                    Bucket: params.bucket,
                    Key: params.key,
                    CopySource: `${params.sourceBucket}/${params.sourceKey}`,
                    ContentType: params.contentType,
                    Metadata: params.metadata,
                    MetadataDirective: "REPLACE",
                }),
            );
        },
    };
}

interface S3HelpersOptions {
    bucket: string;
    tenantId: string;
    pipelineId: string;
    executionId: string;
    correlationId: string;
    /**
     * The authoritative execution prefix handed down through the SFN `context`
     * block (`context.execution_prefix`). When provided it is used verbatim for
     * every key built here.
     *
     * Prefer passing it. The derived form below uses `pipelineId`, but the ASL
     * may carry a DISPLAY name there (e.g. the state-machine name
     * `{prefix}-pipeline-{uuid}`), so the derived prefix can disagree with the
     * prefix the trigger worker actually seeded objects under. A node writing
     * to the derived prefix then persists documents nobody else reads — the
     * step inspector points at URIs that do not exist. Matches the Python
     * `S3Helpers(execution_prefix=...)` option.
     */
    executionPrefix?: string;
    /** Injectable transport for tests; defaults to a lazy @aws-sdk/client-s3 transport. */
    transport?: S3Transport;
}

/**
 * Injectable S3 read/write helper wired onto NodeContext as `ctx.s3`.
 *
 * All writes carry the execution-scoped prefix enforcement and the
 * correlation-id metadata stamp described in the module docstring.
 */
export class S3Helpers {
    readonly bucket: string;
    readonly tenantId: string;
    readonly pipelineId: string;
    readonly executionId: string;
    readonly correlationId: string;
    private transport?: S3Transport;
    /** Explicit prefix from the SFN context block, normalised to one trailing slash. */
    private readonly explicitExecutionPrefix?: string;
    /**
     * Staged artifacts recorded by {@link publishManagedBytes}, in
     * `{name, role, s3_uri, content_type, size_bytes}` shape (snake_case —
     * these merge verbatim into the run's artifact records at persist time,
     * so published essence appears on the step row without the step-evidence
     * route's `discover=true` prefix sweep).
     */
    readonly publishedArtifacts: Array<Record<string, unknown>> = [];

    /** Retries attempted on transient SDK failures (1 retry = 2 total attempts). */
    private static readonly MAX_RETRIES = 1;

    constructor(opts: S3HelpersOptions) {
        this.bucket = opts.bucket;
        this.tenantId = opts.tenantId;
        this.pipelineId = opts.pipelineId;
        this.executionId = opts.executionId;
        this.correlationId = opts.correlationId;
        this.transport = opts.transport;
        this.explicitExecutionPrefix = opts.executionPrefix
            ? `${opts.executionPrefix.replace(/\/+$/, "")}/`
            : undefined;
    }

    // ------------------------------------------------------------------
    // Path builders — handlers never compose S3 keys by hand
    // ------------------------------------------------------------------

    /**
     * The execution-scoped S3 key prefix (no leading slash, trailing `/`).
     *
     * The explicit prefix from the SFN context block wins; the derived form is
     * a fallback for callers constructed without one (direct invocation,
     * older tests). See `S3HelpersOptions.executionPrefix` for why the derived
     * form is not always right.
     */
    get executionPrefix(): string {
        return (
            this.explicitExecutionPrefix ??
            `executions/${this.tenantId}/${this.pipelineId}/${this.executionId}/`
        );
    }

    private executionUri(suffix: string): string {
        return `s3://${this.bucket}/${this.executionPrefix}${suffix}`;
    }

    /** Canonical `input.json` URI for a node instance. */
    nodeInputUri(instanceId: string): string {
        return this.executionUri(`nodes/${instanceId}/input.json`);
    }

    /** Canonical `output.json` URI for a node instance. */
    nodeOutputUri(instanceId: string): string {
        return this.executionUri(`nodes/${instanceId}/output.json`);
    }

    /** Canonical `metadata.json` URI for a node instance. */
    nodeMetadataUri(instanceId: string): string {
        return this.executionUri(`nodes/${instanceId}/metadata.json`);
    }

    /** Canonical `error.json` URI for a node instance. */
    nodeErrorUri(instanceId: string): string {
        return this.executionUri(`nodes/${instanceId}/error.json`);
    }

    /**
     * Canonical `resolved-config.json` URI for a node instance.
     *
     * The fully-substituted config the handler ran with, secrets in reference
     * form. Distinct from the authored template stored on the pipeline, and the
     * only answer to "what value did this parameter ACTUALLY get at runtime".
     */
    /** The outbound calls the handler made, with requests and responses (call_recorder). */
    nodeCallsUri(instanceId: string): string {
        return this.executionUri(`nodes/${instanceId}/calls.json`);
    }

    nodeResolvedConfigUri(instanceId: string): string {
        return this.executionUri(`nodes/${instanceId}/resolved-config.json`);
    }

    /** Canonical artifact URI for a named file under a node instance. */
    nodeArtifactUri(instanceId: string, name: string): string {
        return this.executionUri(`nodes/${instanceId}/artifacts/${name}`);
    }

    // ------------------------------------------------------------------
    // Reads
    // ------------------------------------------------------------------

    /**
     * Fetch `uri` from S3 as raw bytes.
     *
     * Reads are NOT prefix-enforced — a node legitimately reads its SOURCE
     * media from wherever the asset lives (a connector bucket, the derived
     * bucket), which is outside its own execution prefix. The prefix invariant
     * exists to stop a buggy handler WRITING outside its tenant
     * boundary; a read is bounded by the Lambda's IAM policy instead. Matches
     * the Python `S3Helpers.get_json`, which is likewise unguarded.
     */
    async getBytes(uri: string): Promise<Uint8Array> {
        const { bucket, key } = parseS3Uri(uri);
        const transport = await this.getTransport();
        return transport.getObject({ bucket, key });
    }

    /** Fetch `uri` from S3 and decode it as JSON. */
    async getJson(uri: string): Promise<Record<string, unknown>> {
        const body = await this.getBytes(uri);
        return JSON.parse(new TextDecoder().decode(body)) as Record<string, unknown>;
    }

    // ------------------------------------------------------------------
    // Writes — execution-prefix enforced
    // ------------------------------------------------------------------

    /**
     * Write `data` as JSON to `uri` under the execution prefix.
     * @throws PrefixViolationError when the destination escapes the execution scope.
     */
    async putJson(uri: string, data: Record<string, unknown>): Promise<void> {
        const body = new TextEncoder().encode(JSON.stringify(data));
        await this.putBytes(uri, body, "application/json");
    }

    /**
     * Write raw bytes to `uri` under the execution prefix.
     * @throws PrefixViolationError when the destination escapes the execution scope.
     */
    async putBytes(uri: string, body: Uint8Array, contentType: string): Promise<void> {
        const { bucket, key } = parseS3Uri(uri);
        this.enforcePrefix(bucket, key);
        // A node that put one of its own API keys into what it writes has a bug;
        // the write is REFUSED rather than scrubbed (redaction.ts).
        redaction.assertNoSecret(body, { where: uri });

        const transport = await this.getTransport();
        const metadata = { [CORRELATION_METADATA_KEY]: this.correlationId };

        let lastError: unknown;
        for (let attempt = 0; attempt <= S3Helpers.MAX_RETRIES; attempt++) {
            // Checked per attempt: the guard can fire while a write is retrying.
            refuseIfAbandoned(`a write to ${uri}`);
            try {
                await transport.putObject({ bucket, key, body, contentType, metadata });
                return;
            } catch (err) {
                lastError = err;
                if (attempt >= S3Helpers.MAX_RETRIES) throw err;
            }
        }
        // Defensive fallback — the loop either returned or re-threw.
        if (lastError !== undefined) throw lastError;
    }

    // ------------------------------------------------------------------
    // Publishing managed essence — stage in the step folder, then copy
    // ------------------------------------------------------------------

    /**
     * Stage bytes in this step's folder, then copy them to `destinationUri`.
     *
     * **This is the only sanctioned way for a node to publish managed
     * essence.** Every byte a node produces lands in its own step folder
     * first, and the managed (Derived) copy is made from there.
     *
     * Why staging rather than writing straight to the Derived location:
     *
     * - **The evidence has to outlive the run.** Essence written only to its
     *   Derived representation path is outside the execution prefix, so the
     *   step-evidence scope guard cannot list or presign it and the step
     *   inspector shows nothing for the step that produced it. Staging is what
     *   makes "show me what this step produced" answerable after the execution
     *   has finished.
     * - **It costs nothing durable.** The pipeline-data bucket expires every
     *   object after 90 days, so the staged copy self-cleans while the Derived
     *   copy remains canonical and permanent.
     * - **It keeps the prefix invariant real.** The staged write goes through
     *   {@link putBytes} and is prefix-enforced; the Derived write is
     *   a server-side CopyObject from that verified object rather than an
     *   unbounded PutObject a node could aim anywhere.
     *
     * This **supersedes** the write-allowlist extension ("resolved
     * decision #7" — write managed bytes directly to the registered prefix, no
     * copy), which was never implemented in either runtime.
     *
     * Byte-for-byte parity with Python
     * `S3Helpers.publish_managed_bytes`; `runtime_parity.test.mjs` pins them
     * together.
     *
     * @returns `destinationUri`, for convenience when building the component.
     * @throws PrefixViolationError when the staged key escapes the execution scope.
     */
    async publishManagedBytes(opts: {
        instanceId: string;
        name: string;
        body: Uint8Array;
        contentType: string;
        destinationUri: string;
    }): Promise<string> {
        const stagedUri = this.nodeArtifactUri(opts.instanceId, opts.name);
        await this.putBytes(stagedUri, opts.body, opts.contentType);
        await this.copyToManaged({
            stagedUri,
            destinationUri: opts.destinationUri,
            contentType: opts.contentType,
        });
        this.publishedArtifacts.push({
            name: opts.name,
            role: "artifact",
            s3_uri: stagedUri,
            content_type: opts.contentType,
            size_bytes: opts.body.byteLength,
        });
        return opts.destinationUri;
    }

    /**
     * Server-side copy a staged object to its managed destination.
     *
     * Split out from {@link publishManagedBytes} for producers whose bytes are
     * already staged — a tool that wrote straight to the step folder, or a
     * prefix of thousands of tiles copied one entry at a time.
     *
     * The source MUST be inside the execution prefix: a copy is only
     * trustworthy as a publish step if what it copies was itself written under
     * the invariant.
     */
    async copyToManaged(opts: {
        stagedUri: string;
        destinationUri: string;
        contentType?: string;
    }): Promise<string> {
        const src = parseS3Uri(opts.stagedUri);
        this.enforcePrefix(src.bucket, src.key);
        const dst = parseS3Uri(opts.destinationUri);

        const transport = await this.getTransport();
        refuseIfAbandoned(`a copy to ${opts.destinationUri}`);
        await transport.copyObject({
            sourceBucket: src.bucket,
            sourceKey: src.key,
            bucket: dst.bucket,
            key: dst.key,
            contentType: opts.contentType,
            metadata: { [CORRELATION_METADATA_KEY]: this.correlationId },
        });
        return opts.destinationUri;
    }

    // ------------------------------------------------------------------
    // Internal
    // ------------------------------------------------------------------

    /** Guard: throw unless `key` lives under the execution prefix. */
    private enforcePrefix(bucket: string, key: string): void {
        const expected = this.executionPrefix;
        if (bucket !== this.bucket || !key.startsWith(expected)) {
            throw new PrefixViolationError({
                bucket,
                key,
                expectedPrefix: `s3://${this.bucket}/${expected}`,
            });
        }
    }

    private async getTransport(): Promise<S3Transport> {
        if (this.transport === undefined) {
            this.transport = defaultTransport ?? (await createSdkTransport());
        }
        return this.transport;
    }
}
