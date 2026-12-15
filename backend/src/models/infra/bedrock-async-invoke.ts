/**
 * Bedrock `StartAsyncInvoke` / `GetAsyncInvoke` adapter, plus the S3 read of the
 * output the invocation writes.
 *
 * AWS SDK imports are allowed in the infra layer.
 *
 * Why this exists at all: TwelveLabs Marengo Embed 2.7 / 3.0 on Bedrock have no
 * synchronous entry point. `InvokeModel` is not implemented for them — the only
 * way to embed a video, an audio track or an image with Marengo is to start an
 * asynchronous invocation, let Bedrock write a JSON result to an S3 prefix you
 * nominate, and read it back. That makes S3 part of the *invocation protocol*
 * here, not a storage choice, which is why the bucket is resolved from the
 * environment rather than passed per call.
 *
 * Bedrock does **not** emit EventBridge events for `StartAsyncInvoke`
 * (EventBridge covers model-customization and batch-inference jobs only), so
 * completion is discovered by polling `GetAsyncInvoke`. The async job worker owns
 * the polling budget and re-drives through SQS when an invocation outlives one
 * Lambda; this module stays a thin, stateless wrapper so that policy lives in
 * exactly one place.
 *
 * Covers async embed and async job execution.
 */

import {
    BedrockRuntimeClient,
    StartAsyncInvokeCommand,
    GetAsyncInvokeCommand,
} from '@aws-sdk/client-bedrock-runtime';
import { S3Client, GetObjectCommand, ListObjectsV2Command } from '@aws-sdk/client-s3';
import { Logger } from '@aws-lambda-powertools/logger';

const logger = new Logger({ serviceName: 'models-bedrock-async' });

/** Bucket Bedrock writes async invocation output into (the runtime-data bucket, `models/` prefix). */
const OUTPUT_BUCKET = process.env.MODELS_ASYNC_OUTPUT_BUCKET ?? '';

/**
 * Key the output is encrypted with. The bucket default is the platform CMK, and Bedrock
 * writes with the caller's credentials, so the key is named on the request instead of
 * left to the bucket default.
 */
const OUTPUT_KMS_KEY_ARN = process.env.MODELS_ASYNC_OUTPUT_KMS_KEY_ARN ?? '';

/** Terminal and non-terminal states reported by `GetAsyncInvoke`. */
export type AsyncInvokeStatus = 'InProgress' | 'Completed' | 'Failed';

export interface StartedAsyncInvocation {
    invocationArn: string;
    /** `s3://bucket/prefix/` the invocation writes its output under. */
    outputS3Uri: string;
}

export interface AsyncInvocationState {
    status: AsyncInvokeStatus;
    failureMessage: string | null;
    /** Present once Bedrock reports where it wrote the output. */
    outputS3Uri: string | null;
}

/** Raised when async invocation is attempted without an output bucket configured. */
export class AsyncOutputBucketMissingError extends Error {
    readonly code = 'ASYNC_OUTPUT_BUCKET_MISSING';
    constructor() {
        super(
            'MODELS_ASYNC_OUTPUT_BUCKET is not configured; asynchronous model invocation ' +
                'cannot write its result and would fail inside Bedrock.',
        );
        this.name = 'AsyncOutputBucketMissingError';
    }
}

// ─── Clients ──────────────────────────────────────────────────────────

const clients = new Map<string, BedrockRuntimeClient>();
let s3Client: S3Client | null = null;

/**
 * Region-pinned Bedrock client.
 *
 * Cached per region rather than created per call because the async job worker
 * polls the same invocation many times across warm invocations. Cross-region
 * inference profiles are NOT supported for async invocation, so the region here
 * must be the model's own region — the caller passes `resolvedModel.region` and
 * this function never substitutes a default.
 */
function bedrockFor(region: string): BedrockRuntimeClient {
    let client = clients.get(region);
    if (!client) {
        client = new BedrockRuntimeClient({ region });
        clients.set(region, client);
    }
    return client;
}

function s3(): S3Client {
    s3Client ??= new S3Client({});
    return s3Client;
}

// ─── Output location ──────────────────────────────────────────────────

/**
 * The S3 prefix an invocation for `jobId` writes into.
 *
 * Under `models/`, tenant-first. Not under `tenants/`: per-pipeline roles hold a grant
 * on `tenants/{tenant}/*` in the runtime-data bucket and must not reach model output.
 * Must match `ModelsServiceConstants.ASYNC_OUTPUT_ROOT`.
 */
export function outputPrefixFor(tenantId: string, jobId: string, purpose = 'embed'): string {
    return `models/${tenantId}/${purpose}/${jobId}/`;
}

function requireOutputBucket(): string {
    if (!OUTPUT_BUCKET) throw new AsyncOutputBucketMissingError();
    return OUTPUT_BUCKET;
}

// ─── Operations ───────────────────────────────────────────────────────

/**
 * Start an asynchronous model invocation.
 *
 * @param region - The model's own region. Must not be a cross-region profile
 *   region; async invocation rejects inference-profile ids.
 * @param modelId - Bedrock model id (bare foundation-model id for Marengo).
 * @param modelInput - Provider-native request body.
 * @param tenantId - Tenant, used to partition the output prefix.
 * @param jobId - This service's job id, used as the output prefix leaf so the
 *   result is addressable from the job record alone.
 */
export async function startAsyncInvoke(params: {
    region: string;
    modelId: string;
    modelInput: Record<string, unknown>;
    tenantId: string;
    jobId: string;
    /**
     * Prefix segment for the output, so a video's mp4 is not filed under the
     * embedding prefix. Defaults to `embed` for the original caller.
     */
    purpose?: string;
    /**
     * Bedrock's idempotency token (`clientRequestToken`). A repeated start with the
     * same token returns the SAME invocation instead of starting (and billing) a
     * second one — what makes a redelivered job's start safe. 1–256 characters of
     * `[a-zA-Z0-9-]`.
     */
    clientRequestToken?: string;
}): Promise<StartedAsyncInvocation> {
    const bucket = requireOutputBucket();
    const prefix = outputPrefixFor(params.tenantId, params.jobId, params.purpose);
    const s3Uri = `s3://${bucket}/${prefix}`;

    const response = await bedrockFor(params.region).send(
        new StartAsyncInvokeCommand({
            modelId: params.modelId,
            // Bedrock types `modelInput` as its own `DocumentType`, which a plain
            // `Record<string, unknown>` does not structurally satisfy even though
            // it serializes identically. Cast at this single boundary rather than
            // typing the builders against an SDK-internal type, so the Marengo
            // request shape stays expressed in plain objects.
            modelInput: params.modelInput as unknown as Record<string, never>,
            outputDataConfig: {
                s3OutputDataConfig: {
                    s3Uri,
                    ...(OUTPUT_KMS_KEY_ARN ? { kmsKeyId: OUTPUT_KMS_KEY_ARN } : {}),
                },
            },
            ...(params.clientRequestToken
                ? { clientRequestToken: params.clientRequestToken }
                : {}),
        }),
    );

    const invocationArn = response.invocationArn;
    if (!invocationArn) {
        throw new Error('Bedrock StartAsyncInvoke returned no invocationArn');
    }

    logger.info('Started Bedrock async invocation', {
        invocationArn,
        modelId: params.modelId,
        region: params.region,
        outputS3Uri: s3Uri,
    });

    return { invocationArn, outputS3Uri: s3Uri };
}

/** Poll an invocation's current state. */
export async function getAsyncInvoke(
    region: string,
    invocationArn: string,
): Promise<AsyncInvocationState> {
    const response = await bedrockFor(region).send(
        new GetAsyncInvokeCommand({ invocationArn }),
    );
    return {
        status: (response.status as AsyncInvokeStatus) ?? 'InProgress',
        failureMessage: response.failureMessage ?? null,
        outputS3Uri: response.outputDataConfig?.s3OutputDataConfig?.s3Uri ?? null,
    };
}

/** Split an `s3://bucket/key` URI into its parts. */
export function parseS3Uri(uri: string): { bucket: string; key: string } {
    const withoutScheme = uri.replace(/^s3:\/\//, '');
    const slash = withoutScheme.indexOf('/');
    if (slash < 0) return { bucket: withoutScheme, key: '' };
    return { bucket: withoutScheme.slice(0, slash), key: withoutScheme.slice(slash + 1) };
}

/**
 * Read and parse every JSON object Bedrock wrote under an output prefix.
 *
 * Returns the parsed documents in key order. All JSON objects under the prefix
 * are read rather than only a hardcoded `output.json`: Bedrock's async output
 * layout varies by model (some write `output.json`, some write one file per
 * segment), and a hardcoded filename turns a working invocation into a "job
 * succeeded but produced nothing" mystery.
 *
 * `manifest.json` is EXCLUDED. Bedrock writes it alongside the real output as a
 * job-metadata sidecar (`{"requestId": "..."}`) — it is valid JSON with no
 * embedding in it, and it sorts *before* `output.json`, so reading it made the
 * very first successful Marengo invocation fail as
 * `EMBEDDING_SHAPE_UNRECOGNIZED` on the sidecar while the actual 512-dim vector
 * sat unread in the next object. Excluding by name rather than tolerating a
 * shapeless document keeps a genuinely empty model output loud.
 */
const _SIDECAR_OBJECT_NAMES = new Set(['manifest.json']);

export async function readAsyncOutputDocuments(outputS3Uri: string): Promise<unknown[]> {
    const { bucket, key } = parseS3Uri(outputS3Uri);
    const prefix = key.endsWith('/') || key === '' ? key : `${key}/`;

    // Paginate. A model that writes one object per segment can exceed a single
    // page on a long video, and a truncated listing would return part of the
    // asset's vectors as if it were all of them — silent partial loss, which is
    // worse than an error.
    const keys: string[] = [];
    let continuationToken: string | undefined;
    do {
        const listed = await s3().send(
            new ListObjectsV2Command({
                Bucket: bucket,
                Prefix: prefix,
                MaxKeys: 1000,
                ContinuationToken: continuationToken,
            }),
        );
        for (const object of listed.Contents ?? []) {
            const objectKey = object.Key;
            if (typeof objectKey !== 'string' || !objectKey.endsWith('.json')) continue;
            if (_SIDECAR_OBJECT_NAMES.has(objectKey.slice(objectKey.lastIndexOf('/') + 1))) {
                continue;
            }
            keys.push(objectKey);
        }
        continuationToken = listed.IsTruncated ? listed.NextContinuationToken : undefined;
    } while (continuationToken);
    keys.sort();

    if (keys.length === 0) {
        throw new Error(`No JSON output found under ${outputS3Uri}`);
    }

    const documents: unknown[] = [];
    for (const objectKey of keys) {
        const object = await s3().send(
            new GetObjectCommand({ Bucket: bucket, Key: objectKey }),
        );
        const body = await object.Body?.transformToString();
        if (!body) continue;
        try {
            documents.push(JSON.parse(body));
        } catch {
            logger.warn('Skipping non-JSON async output object', { key: objectKey });
        }
    }

    if (documents.length === 0) {
        throw new Error(`Async output under ${outputS3Uri} contained no parsable JSON`);
    }
    return documents;
}

/** A media object written by an asynchronous invocation. */
export interface AsyncOutputObject {
    key: string;
    bytes: Buffer;
    contentType: string | null;
}

/**
 * Read the first media object an invocation wrote, by extension.
 *
 * Separate from {@link readAsyncOutputDocuments} because a generated video is
 * bytes, not a JSON document: nova-reel writes `output.mp4` alongside a
 * `manifest.json`, and parsing the mp4 as JSON is how the manifest ends up being
 * mistaken for the result.
 *
 * Returns the first match in sorted order rather than every object: the video
 * families write one clip per invocation, and a caller wanting more should say so
 * explicitly rather than inherit a list it does not expect.
 */
export async function readAsyncOutputMedia(
    outputS3Uri: string,
    extensions: readonly string[],
): Promise<AsyncOutputObject> {
    const { bucket, key } = parseS3Uri(outputS3Uri);
    const prefix = key.endsWith('/') || key === '' ? key : `${key}/`;

    const keys: string[] = [];
    let continuationToken: string | undefined;
    do {
        const listed = await s3().send(
            new ListObjectsV2Command({
                Bucket: bucket,
                Prefix: prefix,
                MaxKeys: 1000,
                ContinuationToken: continuationToken,
            }),
        );
        for (const object of listed.Contents ?? []) {
            const objectKey = object.Key;
            if (typeof objectKey !== 'string') continue;
            if (extensions.some((ext) => objectKey.toLowerCase().endsWith(ext))) {
                keys.push(objectKey);
            }
        }
        continuationToken = listed.IsTruncated ? listed.NextContinuationToken : undefined;
    } while (continuationToken);
    keys.sort();

    if (keys.length === 0) {
        // Named with the extensions looked for: the usual cause is a model whose
        // output is a different container than the caller assumed, and the prefix
        // alone does not say that.
        throw new Error(
            `No ${extensions.join('/')} output found under ${outputS3Uri}`,
        );
    }

    const object = await s3().send(new GetObjectCommand({ Bucket: bucket, Key: keys[0] }));
    const body = await object.Body?.transformToByteArray();
    if (!body || body.length === 0) {
        throw new Error(`Async output object ${keys[0]} was empty`);
    }

    return {
        key: keys[0],
        bytes: Buffer.from(body),
        contentType: object.ContentType ?? null,
    };
}
