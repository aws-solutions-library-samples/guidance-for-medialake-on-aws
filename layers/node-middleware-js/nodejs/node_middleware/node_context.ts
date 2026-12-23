/**
 * The Node Execution Contract's data types and context construction (JS).
 *
 * A field-for-field peer of the Python middleware's
 * `medialake_node_core/context.py` plus the context-building and
 * input-resolution phases of `node_middleware/decorator.py`. One contract,
 * two runtimes — `runtime_parity.test.mjs` pins the two together.
 *
 * ## Naming
 *
 * `NodeContext` uses **snake_case** because it mirrors the SFN `context` block
 * field-for-field; reading `ctx.step_name` next to `context.step_name` in the
 * ASL is the point. `NodeInput` is the same, because it mirrors the persisted
 * `output.json` envelope. `NodeOutput` is a pure API type that never appears on
 * the wire, so it uses camelCase.
 */

import { randomUUID } from "node:crypto";

import { AssetAccessor } from "./assets.ts";
import type { ResolvedSubject } from "./assets.ts";
import { CostMeter } from "./metering.ts";
import type { ArtifactRecord, ModelInvocationRecord, NodeRunIdentity } from "./node_run_events.ts";
import { isMissingObject, S3Helpers } from "./s3.ts";
import { CredentialStore } from "./credentials.ts";
import { ExternalHttp } from "./external_http.ts";
import { StateStore } from "./state.ts";
import * as redaction from "./redaction.ts";
import { contributionFromResult, envelopeGeneration, normalizeContribution, type Contribution } from "./provenance.ts";

// ---------------------------------------------------------------------------
// The SFN context block
// ---------------------------------------------------------------------------

/** One inbound edge for wave-based S3 input assembly (primary first). */
export interface InputSource {
    instance_id?: string;
    alias?: string;
    handle?: string;
}

/**
 * The SFN `context` block a node Lambda is invoked with, as produced by
 * `PipelinesSfnGenerator._build_node_context`. Loosely typed on purpose: this
 * module reads only the fields it needs and must ignore everything else
 * (open-content).
 */
export interface SfnContextBlock {
    pipeline_id?: string;
    /** The pipeline's name, from the start input. */
    pipeline_name?: string;
    /** User id of the person who started the run; "" when no person did. */
    triggered_by?: string;
    execution_id?: string;
    tenant_id?: string;
    node_id?: string;
    instance_id?: string;
    version?: string;
    config?: Record<string, unknown>;
    correlation_id?: string;
    data_bucket?: string;
    derived_bucket?: string;
    execution_prefix?: string;
    /** `$$.State.Name` — the step-row key. Without it no step row is written. */
    step_name?: string;
    /**
     * `$$.Execution.Id` — the execution's ARN.
     *
     * A different fact from `execution_id` (the NAME) and not derivable from it: the ARN
     * also needs the state-machine name, which a node does not otherwise know. Present so
     * a node can read its own execution history.
     */
    execution_arn?: string;
    /** `$$.Execution.RedriveCount` — the step-row ATTEMPT# discriminator. */
    redrive_epoch?: number;
    /** `$$.State.RetryCount` — the in-state retry counter. */
    retry_attempt?: number;
    input_sources?: InputSource[];
    alias_map?: Record<string, string>;
    aliases?: Record<string, string>;
    /** Trigger instance ids; see `ResolveNodeVariablesOptions.triggerInstances`. */
    trigger_instances?: string[];
    /** The compiled pipeline-state block; present only on state nodes. */
    state?: Record<string, unknown>;
    /** The run's state group from `$.context.state_group` ("" when it has none). */
    state_group?: string;
    parent_pipeline_id?: string;
    parent_execution_id?: string;
    root_execution_id?: string;
    manifest_digest?: string;
    pipeline_version?: string | number;
    draft_id?: string;
    [key: string]: unknown;
}

/**
 * Pull the context block out of a node event.
 *
 * The wave-based ASL always invokes a node with `{context: {...}}` (plus
 * `taskToken` at the top level for callback states). A flat shape — identity
 * fields at the top level — is also accepted for direct/manual invocation,
 * matching the Python `_extract_context`.
 */
export function extractContextBlock(event: unknown): SfnContextBlock {
    if (event === null || typeof event !== "object") return {};
    const record = event as Record<string, unknown>;
    const nested = record.context;
    if (nested !== null && typeof nested === "object" && !Array.isArray(nested)) {
        return nested as SfnContextBlock;
    }
    return record as SfnContextBlock;
}

/** Identity fields a context block MUST carry, mirroring Python's list. */
export const REQUIRED_CONTEXT_FIELDS = [
    "pipeline_id",
    "execution_id",
    "tenant_id",
    "node_id",
    "instance_id",
    "version",
] as const;

// ---------------------------------------------------------------------------
// NodeInput / NodeOutput
// ---------------------------------------------------------------------------

/**
 * One resolved input envelope, mirroring the persisted `output.json` shape.
 *
 * `inputs` carries the fan-in map keyed by upstream alias; the top-level
 * fields carry the PRIMARY inbound edge, so single-input handlers are
 * unaffected by fan-in.
 */
export interface NodeInput {
    data: Record<string, unknown>;
    source_instance_id: string;
    source_handle: string;
    artifacts: Record<string, string>;
    inputs: Record<string, NodeInput>;
    /** Generation contributions the upstream envelope carried (see provenance.ts). */
    generation?: Contribution[];
    generation_truncated?: boolean;
}

export function emptyNodeInput(sourceInstanceId = "trigger"): NodeInput {
    return {
        data: {},
        source_instance_id: sourceInstanceId,
        source_handle: "",
        artifacts: {},
        inputs: {},
    };
}

/** Coerce a persisted envelope into a `NodeInput`. */
function envelopeToInput(
    envelope: Record<string, unknown>,
    fallbackSourceInstanceId: string,
    sourceHandleOverride?: string,
): NodeInput {
    const data = envelope.data;
    const artifacts = envelope.artifacts;
    const [generation, generationTruncated] = envelopeGeneration(envelope);
    return {
        generation,
        generation_truncated: generationTruncated,
        data: data !== null && typeof data === "object" ? { ...(data as object) } : {},
        source_instance_id: String(envelope.source_instance_id || fallbackSourceInstanceId),
        source_handle: String(sourceHandleOverride || envelope.source_handle || ""),
        artifacts:
            artifacts !== null && typeof artifacts === "object"
                ? ({ ...(artifacts as object) } as Record<string, string>)
                : {},
        inputs: {},
    };
}

/**
 * The structured return value for a node handler.
 *
 * A handler may return a plain object, which is treated as `data` (matching
 * Python's `_normalise_output`). Return a `NodeOutput` when you need to
 * declare artifacts, a non-default status, or a routing key.
 */
export class NodeOutput {
    /** JSON-serialisable payload persisted as `output.json` and forwarded downstream. */
    readonly data: Record<string, unknown>;
    /**
     * Either `Uint8Array`/`Buffer` blobs — uploaded by the middleware under
     * `artifacts/{name}` and typed from the name — or already-uploaded `s3://`
     * URIs, recorded verbatim.
     */
    readonly artifacts: Record<string, Uint8Array | string>;
    /** `"completed"` (default), or `"failed"`/`"skipped"` to short-circuit without throwing. */
    readonly status: string;
    /** Human-readable message when `status` is not `"completed"`. */
    readonly error: string | null;
    /**
     * Bounded control scalar surfaced into the SFN response as `routed_to`.
     * Must match `^[a-z0-9_-]{1,64}$`; an invalid value is a non-retryable
     * contract error.
     */
    readonly routingKey: string | null;
    /**
     * Map prepare control block. DECLARED FOR PARITY
     * ONLY: inline Map/Reduce is Python-only — the JS decorator does not
     * process this field, and a JS node setting it is a contract error at
     * the compiled Map chain (the map-items node is Python).
     */
    readonly map_control: Record<string, unknown> | null;

    constructor(
        opts: {
            data?: Record<string, unknown>;
            artifacts?: Record<string, Uint8Array | string>;
            status?: string;
            error?: string | null;
            routingKey?: string | null;
            map_control?: Record<string, unknown> | null;
        } = {},
    ) {
        this.data = opts.data ?? {};
        this.artifacts = opts.artifacts ?? {};
        this.status = opts.status ?? "completed";
        this.error = opts.error ?? null;
        this.routingKey = opts.routingKey ?? null;
        this.map_control = opts.map_control ?? null;
    }
}

/** Coerce a handler return value into a `NodeOutput` (mirrors `_normalise_output`). */
export function normaliseOutput(result: unknown): NodeOutput {
    if (result instanceof NodeOutput) return result;
    if (result === null || result === undefined) return new NodeOutput();
    if (typeof result === "object" && !Array.isArray(result)) {
        return new NodeOutput({ data: result as Record<string, unknown> });
    }
    // Fallback: wrap scalars/arrays into a dict under `value`.
    return new NodeOutput({ data: { value: result } });
}

// ---------------------------------------------------------------------------
// Logger
// ---------------------------------------------------------------------------

const LEVELS: Record<string, number> = { DEBUG: 10, INFO: 20, WARN: 30, WARNING: 30, ERROR: 40 };

export interface NodeLogger {
    debug(message: string, extra?: Record<string, unknown>): void;
    info(message: string, extra?: Record<string, unknown>): void;
    warn(message: string, extra?: Record<string, unknown>): void;
    error(message: string, extra?: Record<string, unknown>): void;
}

/**
 * Structured JSON logger with the correlation keys injected on every line.
 *
 * Emits one JSON object per line to stdout, which is what CloudWatch Logs
 * Insights and the per-step log reader both parse. `node_run_id` is on every
 * line deliberately: it is what the per-step log correlation filter matches
 * on, so a line without it cannot be attributed to a step.
 */
export function createLogger(keys: Record<string, unknown>): NodeLogger {
    const configured = (
        process.env.POWERTOOLS_LOG_LEVEL ??
        process.env.LOG_LEVEL ??
        "INFO"
    ).toUpperCase();
    const threshold = LEVELS[configured] ?? LEVELS.INFO;

    const emit = (level: string, message: string, extra?: Record<string, unknown>): void => {
        if ((LEVELS[level] ?? LEVELS.INFO) < threshold) return;
        try {
            // Scrubbed of the invocation's registered secrets (redaction.ts) as a
            // whole line, so a value is caught in the message, an extra field, or
            // a key alike.
            process.stdout.write(
                redaction.scrub(
                    JSON.stringify({
                        level,
                        message,
                        timestamp: new Date().toISOString(),
                        ...keys,
                        ...(extra ?? {}),
                    }),
                ) + "\n",
            );
        } catch {
            // Logging must never break a run — not even on a circular `extra`.
            try {
                process.stdout.write(`{"level":"${level}","message":${JSON.stringify(message)}}\n`);
            } catch {
                /* give up quietly */
            }
        }
    };

    return {
        debug: (m, e) => emit("DEBUG", m, e),
        info: (m, e) => emit("INFO", m, e),
        warn: (m, e) => emit("WARNING", m, e),
        error: (m, e) => emit("ERROR", m, e),
    };
}

// ---------------------------------------------------------------------------
// NodeContext
// ---------------------------------------------------------------------------

/**
 * Execution context injected into every node handler.
 *
 * Identity fields mirror the SFN `context` block. See the Python
 * `NodeContext` docstring for the per-field rationale; the two are kept in
 * step by `runtime_parity.test.mjs`.
 */
export interface NodeContext {
    // ---- identity (mirrors the SFN context block) ----
    pipeline_id: string;
    execution_id: string;
    correlation_id: string;
    tenant_id: string;
    node_id: string;
    instance_id: string;
    version: string;
    /** The pipeline's name, from the start input. */
    pipeline_name: string;
    /** User id of the person who started the run; "" when an event or a schedule did. */
    triggered_by: string;
    /** SFN state name this run executes (`$$.State.Name`) — the step-row key. */
    step_name: string;
    /** The execution's ARN (`$$.Execution.Id`), for reading its own history. */
    execution_arn: string;
    /** Redrive epoch (`$$.Execution.RedriveCount`) — the step-row ATTEMPT# key. */
    redrive_epoch: number;
    /** In-state SFN retry counter (`$$.State.RetryCount`). */
    retry_attempt: number;
    parent_pipeline_id: string | null;
    parent_execution_id: string | null;
    /** The run at the top of an invoke-pipeline chain (a top-level run's own id). The JS
     * layer has no generation verbs, so it is carried for parity only. */
    root_execution_id: string | null;
    /** Lineage identity of this invocation — one UUID per run. */
    node_run_id: string;

    /**
     * The execution's SUBJECT asset ids, from the trigger envelope
     * (`trigger-output/2`), threaded here by the ASL compiler as `subject_assets`.
     *
     * This is the run's referent — WHAT the pipeline is running on — and it is
     * stable for the whole execution regardless of which node reads it or what any
     * upstream node emitted.
     *
     * A node that needs the subject's BYTES must not build a location from these
     * ids: call `assets.resolveSubject()`, which asks the Asset Service for a
     * representation matching the node's declared `accepts`. These ids are for the
     * cases that need the IDENTITY — spawning a child run on the same subject,
     * attributing a produced representation, or logging.
     */
    subject_asset_ids: string[];

    /**
     * The run's subjects AS REFS, in order: an asset
     * (`{kind: "asset", assetId}`), an asset segment (which adds `extent` and may carry
     * `provenance` and `metadata.versions`), or an entity (`{kind: "entity", entityId}`).
     * Mirrors Python `NodeContext.subject_inputs`. A bare string entry is read as an asset
     * id so a hand-built direct invocation keeps working; malformed entries are skipped.
     */
    subject_inputs: Record<string, unknown>[];

    /**
     * The RESOLVED subject — the representation and components the middleware
     * selected from this node's manifest `consumes.accepts`, before the handler
     * ran (`subject_resolution.ts`).
     *
     * `null` when the node declares no subject requirement, or declares
     * `optional` and the subject could not be resolved. A node that declares
     * `required` and reaches its handler is GUARANTEED a non-null value.
     */
    subject: ResolvedSubject | null;

    // ---- observability coordinates ----
    log_group: string;
    log_stream: string;
    lambda_request_id: string;

    // ---- evidence accumulators (reported on NodeRunCompleted) ----
    /**
     * Documents this run persisted, keyed by role. A role is added only AFTER
     * its write succeeded, so the reader omits a tab rather than offering one
     * that 404s.
     */
    document_uris: Record<string, string>;
    /** Output artifacts with their content types and sizes. */
    artifact_records: ArtifactRecord[];
    /**
     * Generation contributions this run made through the Models Service, in the
     * provenance contract's shape. Recorded by prompt-running nodes via
     * `recordModelInvocationFromResult`; reported on `NodeRunCompleted` and
     * carried on the output envelope.
     */
    model_invocations: ModelInvocationRecord[];
    /** Record one contribution (a contract-shaped record). Drops what names no call. */
    recordModelInvocation(record: unknown): Contribution | undefined;
    /**
     * Record a contribution straight from a Models Service invoke/embed/job
     * result: reads its `generation` snapshot. `role` defaults to the node id.
     */
    recordModelInvocationFromResult(
        result: unknown,
        opts?: { role?: string; promptId?: string; promptAlias?: string },
    ): Contribution | undefined;
    /** Metered units this node consumed; compute is added at completion. */
    cost: CostMeter;

    // ---- config + helpers ----
    config: Record<string, unknown>;
    data_bucket: string;
    derived_bucket: string;
    /** `executions/{tenant}/{pipeline}/{execution}/` — this execution's prefix. */
    execution_prefix: string;
    alias_map: Record<string, string>;
    /** Task token for `.waitForTaskToken` states; empty otherwise. */
    task_token: string;
    logger: NodeLogger;
    assets: AssetAccessor;
    s3: S3Helpers;
    /** Models Service client. Assigned by the wrapper to avoid a circular import. */
    models: unknown;
    /**
     * The pipeline state store (`state.ts`): `ctx.state.pipeline()`, `.step()`,
     * `.execution()`, `.trigger()`. Present on every context; any call raises
     * `StateNotEnabled` when the pipeline has no `settings.state` or the node
     * declares no state. Writes are refused once the timeout guard has fired.
     */
    state: StateStore;
    /**
     * The API keys bound to this node's `integration_reference` fields:
     * `await ctx.credentials.optional("field")` (null when unbound). Values are
     * read lazily and scrubbed from every log line, document and event.
     */
    credentials: CredentialStore;
    /**
     * Unsigned, SSRF-safe HTTPS for third-party APIs — the only client a
     * credential may be sent through. `signedFetch` SigV4-signs and must only
     * reach Media Lake services.
     */
    external_http: ExternalHttp;
    /**
     * Aborted when the timeout guard ends the invocation (reason: the
     * `NodeTimeoutError`). JS cannot stop a running handler, so pass this to
     * `fetch`, SDK calls and loops to stop early. Writes through `ctx.s3` from the
     * handler are refused once it is aborted, whether or not the handler checks.
     */
    signal: AbortSignal;
    /**
     * `{resolved secret value: "secret://NAME"}` for every `{{secrets.*}}`
     * substituted into `config`, so the config can be persisted in reference
     * form. Non-enumerable: it must never be serialised or logged.
     */
    secret_redactions: Record<string, string>;
}

/** Resolve `(log_group, log_stream, request_id)` for this invocation. */
export function resolveLogLocation(lambdaContext: unknown): {
    logGroup: string;
    logStream: string;
    requestId: string;
} {
    const ctx = (lambdaContext ?? {}) as {
        logGroupName?: string;
        logStreamName?: string;
        awsRequestId?: string;
    };
    return {
        logGroup: process.env.AWS_LAMBDA_LOG_GROUP_NAME || String(ctx.logGroupName ?? ""),
        logStream: process.env.AWS_LAMBDA_LOG_STREAM_NAME || String(ctx.logStreamName ?? ""),
        requestId: String(ctx.awsRequestId ?? ""),
    };
}

/**
 * Correlation id for this run.
 *
 * Mirrors the Python `resolve_correlation_id`: the trigger's id wins so a
 * whole pipeline run shares one trace; otherwise fall back to the execution
 * id, which is at least stable per run.
 */
export function resolveCorrelationId(block: SfnContextBlock): string {
    const supplied = block.correlation_id;
    if (typeof supplied === "string" && supplied) return supplied;
    return String(block.execution_id ?? "");
}

/** Build the lineage identity for this invocation from the SFN context block. */
export function identityFromContext(
    block: SfnContextBlock,
    opts: {
        nodeRunId: string;
        logGroup?: string;
        logStream?: string;
        lambdaRequestId?: string;
    },
): NodeRunIdentity {
    return {
        tenantId: String(block.tenant_id ?? ""),
        nodeRunId: opts.nodeRunId,
        nodeInstanceId: String(block.instance_id ?? ""),
        pipelineRunId: String(block.execution_id ?? ""),
        nodeId: String(block.node_id ?? ""),
        nodeVersion: String(block.version ?? ""),
        pipelineId: String(block.pipeline_id ?? ""),
        correlationId: resolveCorrelationId(block),
        manifestDigest:
            typeof block.manifest_digest === "string" ? block.manifest_digest : undefined,
        pipelineVersion:
            block.pipeline_version === undefined || block.pipeline_version === null
                ? undefined
                : (block.pipeline_version as string | number),
        draftId: typeof block.draft_id === "string" ? block.draft_id : undefined,
        stepName: block.step_name ? String(block.step_name) : undefined,
        // The redrive epoch, NOT the in-state retry counter — the lifecycle
        // writer keys step rows by this value and the two must agree.
        //
        // Both default to 0 rather than being omitted, matching the Python
        // middleware (`int(ctx_dict.get(...) or 0)` + a serialiser that drops
        // only None). An absent `attempt` would leave the consumer to infer the
        // step-row key it must agree with, which is exactly the kind of
        // inference that lands evidence on the wrong row.
        attempt: toNonNegativeInt(block.redrive_epoch) ?? 0,
        retryCount: toNonNegativeInt(block.retry_attempt) ?? 0,
        logGroup: opts.logGroup || undefined,
        logStream: opts.logStream || undefined,
        lambdaRequestId: opts.lambdaRequestId || undefined,
    };
}

function toNonNegativeInt(value: unknown): number | undefined {
    const parsed = typeof value === "number" ? value : Number(value);
    if (!Number.isFinite(parsed) || parsed < 0) return undefined;
    return Math.trunc(parsed);
}

/** Data bucket for this run: the ASL context block, then the deploy-injected envs. */
export function resolveDataBucket(block: SfnContextBlock): string {
    return String(
        block.data_bucket ?? process.env.RUNTIME_DATA_BUCKET ?? process.env.DATA_BUCKET ?? "",
    );
}

/**
 * Build the `NodeContext` for this invocation.
 *
 * Throws nothing — validation of the required identity fields is the caller's
 * job (the wrapper classifies that as a non-retryable contract error).
 */
export function buildNodeContext(
    block: SfnContextBlock,
    opts: {
        nodeRunId: string;
        correlationId: string;
        taskToken?: string;
        lambdaContext?: unknown;
        s3?: S3Helpers;
    },
): NodeContext {
    const tenantId = String(block.tenant_id ?? "");
    const pipelineId = String(block.pipeline_id ?? "");
    const executionId = String(block.execution_id ?? "");
    const dataBucket = resolveDataBucket(block);
    const { logGroup, logStream, requestId } = resolveLogLocation(opts.lambdaContext);

    const s3 =
        opts.s3 ??
        new S3Helpers({
            bucket: dataBucket,
            tenantId,
            pipelineId,
            executionId,
            correlationId: opts.correlationId,
            // Use the prefix the trigger worker seeded, never a derived guess:
            // `pipeline_id` may be a display name in the ASL.
            executionPrefix:
                typeof block.execution_prefix === "string" ? block.execution_prefix : undefined,
        });

    const logger = createLogger({
        // The node TYPE, so a query can group or filter by node across pipelines.
        service: String(block.node_id ?? "") || "node_middleware",
        correlation_id: opts.correlationId,
        node_run_id: opts.nodeRunId,
        node_id: String(block.node_id ?? ""),
        instance_id: String(block.instance_id ?? ""),
        execution_id: executionId,
        step_name: String(block.step_name ?? ""),
        execution_arn: String(block.execution_arn ?? ""),
    });

    const nodeId = String(block.node_id ?? "");
    const credentials = new CredentialStore();
    const externalHttp = new ExternalHttp({
        credentials,
        deadline: externalCallDeadline(opts.lambdaContext),
    });
    const ctx: NodeContext = {
        pipeline_id: pipelineId,
        execution_id: executionId,
        correlation_id: opts.correlationId,
        tenant_id: tenantId,
        node_id: nodeId,
        instance_id: String(block.instance_id ?? ""),
        version: String(block.version ?? ""),
        pipeline_name: String(block.pipeline_name ?? ""),
        triggered_by: String(block.triggered_by ?? ""),
        step_name: String(block.step_name ?? ""),
        execution_arn: String(block.execution_arn ?? ""),
        redrive_epoch: toNonNegativeInt(block.redrive_epoch) ?? 0,
        retry_attempt: toNonNegativeInt(block.retry_attempt) ?? 0,
        // "" (a top-level run: every start path writes the keys) reads as null.
        parent_pipeline_id:
            typeof block.parent_pipeline_id === "string" && block.parent_pipeline_id
                ? block.parent_pipeline_id
                : null,
        parent_execution_id:
            typeof block.parent_execution_id === "string" && block.parent_execution_id
                ? block.parent_execution_id
                : null,
        root_execution_id:
            typeof block.root_execution_id === "string" && block.root_execution_id
                ? block.root_execution_id
                : null,
        node_run_id: opts.nodeRunId,
        // Normalised from the compiler's [{assetId}] list. A malformed or absent
        // entry is skipped rather than throwing: an empty subject is legitimate
        // (a schedule trigger acting on no particular asset), and a node that
        // NEEDS one fails where the need is declared, naming itself.
        subject_asset_ids: Array.isArray(block.subject_assets)
            ? (block.subject_assets as unknown[])
                  .map((ref) =>
                      typeof ref === "string"
                          ? ref
                          : typeof ref === "object" && ref !== null
                            ? String((ref as Record<string, unknown>).assetId ?? "")
                            : "",
                  )
                  .filter((id) => id !== "")
            : [],
        subject_inputs: subjectInputs(block.subject_assets),
        subject: null,
        log_group: logGroup,
        log_stream: logStream,
        lambda_request_id: requestId,
        document_uris: {},
        artifact_records: [],
        model_invocations: [],
        recordModelInvocation(record: unknown) {
            // Parity with the Python middleware: a record naming no invocation or
            // no model identifies nothing and is dropped.
            const contribution = normalizeContribution(
                isPlainRecord(record) && !record.role ? { ...record, role: nodeId } : record,
            );
            if (!contribution) return undefined;
            contribution.hops = 0;
            this.model_invocations.push(contribution);
            return contribution;
        },
        recordModelInvocationFromResult(result: unknown, opts = {}) {
            const contribution = contributionFromResult(result, {
                role: opts.role ?? nodeId,
                promptId: opts.promptId,
                promptAlias: opts.promptAlias,
            });
            if (!contribution) return undefined;
            this.model_invocations.push(contribution);
            return contribution;
        },
        cost: new CostMeter(logger),
        config: { ...(block.config ?? {}) },
        data_bucket: dataBucket,
        derived_bucket: String(block.derived_bucket ?? process.env.DERIVED_BUCKET ?? ""),
        execution_prefix: s3.executionPrefix,
        alias_map: { ...(block.alias_map ?? {}) },
        task_token: opts.taskToken ?? "",
        logger,
        assets: new AssetAccessor({
            assetServiceUrl: process.env.ASSET_SERVICE_URL,
            tenantId,
            correlationId: opts.correlationId,
        }),
        s3,
        models: null,
        state: new StateStore(block.state, {
            runGroup: String(block.state_group ?? ""),
            ctxTenantId: tenantId,
            executionId,
            instanceId: String(block.instance_id ?? ""),
            nodeId,
            version: String(block.version ?? ""),
            nodeRunId: opts.nodeRunId,
            subjectAssetIds: Array.isArray(block.subject_assets)
                ? (block.subject_assets as unknown[])
                      .map((ref) =>
                          typeof ref === "string"
                              ? ref
                              : String((ref as Record<string, unknown> | null)?.assetId ?? ""),
                      )
                      .filter((id) => id !== "")
                : [],
            triggerInstanceIds: Array.isArray(block.trigger_instances) ? block.trigger_instances : [],
            logger,
        }),
        credentials,
        external_http: externalHttp,
        // Replaced by the wrapper's controller when the handler runs.
        signal: new AbortController().signal,
        secret_redactions: {},
    };
    Object.defineProperty(ctx, "secret_redactions", { value: {}, enumerable: false, writable: true });
    return ctx;
}

/** Ms `external_http` stops short of the timeout guard (Python's `_EXTERNAL_CALL_MARGIN_S`). */
const EXTERNAL_CALL_MARGIN_MS = 2_000;

/**
 * The `Date.now()` instant third-party calls must finish by: the Lambda deadline
 * less the timeout guard's margin and a little more, so a call in flight returns
 * before the guard fires. Null outside Lambda.
 */
function externalCallDeadline(lambdaContext: unknown): number | null {
    const get = (lambdaContext as { getRemainingTimeInMillis?: () => unknown } | undefined)?.getRemainingTimeInMillis;
    if (typeof get !== "function") return null;
    const remaining = Number(get.call(lambdaContext));
    if (!Number.isFinite(remaining) || remaining <= 0) return null;
    const margin = Math.min(30_000, Math.max(5_000, Math.floor(remaining / 4)));
    return Date.now() + Math.max(remaining - margin - EXTERNAL_CALL_MARGIN_MS, 0);
}

/** Mint the per-invocation lineage identity. */
export function mintNodeRunId(): string {
    return randomUUID();
}

// ---------------------------------------------------------------------------
// Input resolution — the wave-based S3 assembly protocol
// ---------------------------------------------------------------------------

/**
 * Resolve this node's input from S3, mirroring the Python decorator's
 * own-input and fan-in input resolution.
 *
 * The SFN Task payload does NOT thread a `payload_uri`: a node reads its own
 * `input.json` (seeded by the trigger worker for wave-1 nodes) and, when
 * `context.input_sources` is present, assembles one `NodeInput` per inbound
 * edge from that edge's `output.json`. The PRIMARY source (index 0) drives the
 * top-level fields so single-input handlers see their immediate predecessor.
 *
 * Only a missing object is treated as absent; any other read failure is thrown
 * for the wrapper to classify.
 *
 * Records `document_uris.input` only when the read SUCCEEDED. Only an entry
 * node has its own `input.json`; downstream nodes legitimately have none, and
 * recording the role conditionally is what lets the reader omit the Input tab
 * instead of offering one that 404s.
 */
export async function resolveNodeInputs(
    ctx: NodeContext,
    block: SfnContextBlock,
): Promise<NodeInput> {
    let primary = emptyNodeInput("trigger");
    // No data bucket wired (a local/unit-test invocation): there is nothing to
    // read, the same condition under which the wrapper skips every write.
    if (!ctx.s3.bucket) return primary;

    // ---- This node's own input.json ----
    const inputUri = ctx.s3.nodeInputUri(ctx.instance_id);
    let rawInput: Record<string, unknown> | null = null;
    try {
        rawInput = await ctx.s3.getJson(inputUri);
    } catch (err) {
        // Only a MISSING object means "no input"; AccessDenied, throttling or a
        // wrong prefix must fail the run rather than read as an empty input.
        if (!isMissingObject(err)) throw err;
        // A wave-1 node (no input_sources) with no seeded input.json almost
        // always means an execution-prefix mismatch or a trigger seeding
        // failure — surface it. Downstream nodes legitimately have none.
        const sources = block.input_sources;
        if (!Array.isArray(sources) || sources.length === 0) {
            ctx.logger.warn(
                "Wave-1 node found no seeded input.json — proceeding with an empty " +
                    "NodeInput (check trigger worker seeding and context.execution_prefix)",
                { input_uri: inputUri },
            );
        } else {
            ctx.logger.debug("input.json not found, using empty NodeInput", {
                input_uri: inputUri,
            });
        }
    }
    if (rawInput !== null && typeof rawInput === "object") {
        ctx.document_uris.input = inputUri;
        primary = envelopeToInput(rawInput, "trigger");
    }

    // ---- Fan-in — assemble inputs keyed by upstream alias ----
    const sources = Array.isArray(block.input_sources) ? block.input_sources : [];
    const assembled: Record<string, NodeInput> = {};
    for (const [index, source] of sources.entries()) {
        if (source === null || typeof source !== "object") continue;
        const sourceInstance = String(source.instance_id ?? "");
        if (!sourceInstance) continue;
        const alias = String(source.alias || sourceInstance);
        let envelope: Record<string, unknown>;
        try {
            envelope = await ctx.s3.getJson(ctx.s3.nodeOutputUri(sourceInstance));
        } catch (err) {
            // An upstream that wrote nothing (a skipped branch) is left out; one
            // whose output could not be READ fails the run.
            if (!isMissingObject(err)) throw err;
            ctx.logger.debug("upstream output.json missing", { source: sourceInstance });
            continue;
        }
        if (envelope === null || typeof envelope !== "object") continue;
        const resolved = envelopeToInput(envelope, sourceInstance, source.handle);
        resolved.source_instance_id = sourceInstance;
        assembled[alias] = resolved;
        if (index === 0) primary = { ...resolved, inputs: {} };
    }
    if (Object.keys(assembled).length > 0) primary.inputs = assembled;

    return primary;
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
    return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** The run's subjects as refs (mirrors Python `_subject_inputs` in the decorator). */
function subjectInputs(raw: unknown): Record<string, unknown>[] {
    if (!Array.isArray(raw)) return [];
    const out: Record<string, unknown>[] = [];
    for (const ref of raw) {
        if (typeof ref === "string" && ref) {
            out.push({ kind: "asset", assetId: ref });
        } else if (typeof ref === "object" && ref !== null) {
            const r = ref as Record<string, unknown>;
            if (r.assetId || r.entityId) out.push({ ...r });
        }
    }
    return out;
}
