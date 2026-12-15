/**
 * Holding job payloads that do not fit in a DynamoDB item.
 *
 * DynamoDB caps an item at 400 KB. Job requests and results were written inline
 * with no size guard, so a long-context invoke, a 100-input batch, a
 * contract-enforced structured output or a Pegasus segment array could exceed it
 * and the write would fail — for a result, AFTER the provider had been paid. The
 * money was spent, the answer existed, and it was dropped on the floor.
 *
 * Called from `createJob` and `markSucceeded` rather than from any processor, so
 * the guard applies to every job type by construction and no future processor can
 * reintroduce the gap by forgetting about it.
 *
 * Reuses the `models/` prefix of the runtime-data bucket, which exists for the
 * Bedrock `StartAsyncInvoke` protocol: same tenant-first key layout, the bucket's
 * working-artifact expiry, already granted to the worker and the API.
 *
 */

import { GetObjectCommand, PutObjectCommand, S3Client } from '@aws-sdk/client-s3';
import { Sha256 } from '@aws-crypto/sha256-js';
import { defaultProvider } from '@aws-sdk/credential-provider-node';
import { HttpRequest } from '@smithy/protocol-http';
import { SignatureV4 } from '@smithy/signature-v4';
import { Logger } from '@aws-lambda-powertools/logger';
import type { PayloadRef } from './invocation-repository.js';

const logger = new Logger({ serviceName: 'models-job-payload-store' });

const s3 = new S3Client({});

const BUCKET = process.env.MODELS_ASYNC_OUTPUT_BUCKET ?? '';

/**
 * The literal S3 expects as the payload hash of a presigned request.
 *
 * Not imported from a client package: it is a protocol constant, and the two
 * places that export it (`@aws-sdk/client-s3`, `@aws-sdk/s3-request-presigner`)
 * are exactly the dependencies this module's signing avoids.
 */
const UNSIGNED_PAYLOAD = 'UNSIGNED-PAYLOAD';

/**
 * Size above which a payload goes to S3.
 *
 * 256 KB, not 400 KB. The DynamoDB limit applies to the WHOLE item, and a job
 * record also carries its keys, timing, cost, provider handles and attribution —
 * so a payload sized right at the limit would still fail. The headroom is the
 * point.
 */
export const OFFLOAD_THRESHOLD_BYTES = 256 * 1024;

/** How long a presigned result URL stays valid. */
export const RESULT_URL_TTL_SECONDS = 15 * 60;

/** Either the payload itself, or a reference to where it was put. */
export type StoredPayload =
    | { kind: 'inline'; value: Record<string, unknown> }
    | { kind: 'ref'; ref: PayloadRef };

/**
 * Store a payload inline when it is small, and in S3 when it is not.
 *
 * Falls back to inline when no bucket is configured: a missing environment
 * variable must not silently drop a result, and the DynamoDB write will then fail
 * loudly for an oversized payload rather than quietly losing it.
 */
export async function storePayload(
    tenantId: string,
    jobId: string,
    kind: 'request' | 'result',
    payload: Record<string, unknown> | null,
): Promise<StoredPayload> {
    if (payload === null) return { kind: 'inline', value: {} };

    const body = JSON.stringify(payload);
    const sizeBytes = Buffer.byteLength(body, 'utf8');

    if (sizeBytes <= OFFLOAD_THRESHOLD_BYTES) {
        return { kind: 'inline', value: payload };
    }

    if (!BUCKET) {
        logger.error('Payload exceeds the inline limit but no offload bucket is configured', {
            jobId,
            kind,
            sizeBytes,
        });
        return { kind: 'inline', value: payload };
    }

    // Tenant-first under `models/` (the runtime-data bucket leaves this prefix out of
    // its tenant-tag carve-outs, so a tenant-tagged principal cannot reach it).
    const key = `models/${tenantId}/jobs/${jobId}/${kind}.json`;

    await s3.send(
        new PutObjectCommand({
            Bucket: BUCKET,
            Key: key,
            Body: body,
            ContentType: 'application/json',
        }),
    );

    logger.info('Offloaded oversized job payload to S3', { jobId, kind, sizeBytes, key });

    return {
        kind: 'ref',
        ref: { bucket: BUCKET, key, sizeBytes, contentType: 'application/json' },
    };
}

/**
 * Store a generated media artifact and return a reference to it.
 *
 * Media never goes inline. A job result is written to DynamoDB, and base64 of a
 * generated artifact does not fit: an image is often past the 400 KB item limit
 * and an audio or video clip always is. Observed live before this existed — an
 * ace-step clip and a Kling clip both generated successfully at the provider and
 * then failed to persist with `Expression size has exceeded the maximum allowed
 * size`, so the tenant was billed for output the platform then dropped.
 *
 * Returns null when no bucket is configured, which lets the caller degrade to
 * whatever it did before rather than lose the artifact silently.
 */
/**
 * Which conversation produced an artifact, when one did.
 *
 * A job id alone is enough to store an artifact but not enough to find one: an
 * agent turn that generates three variants spends three jobs, and a session that
 * iterates on an image spends many, with nothing in the key relating them. The
 * ids come from `callerContext`, which the agent already populates.
 */
export interface MediaArtifactScope {
    sessionId?: string;
    turnId?: string;
}

/**
 * Where a generated artifact lives.
 *
 * Tenant-first under `models/` in every layout, the same root as `storePayload`.
 *
 * Scoped by session and turn when the caller is a conversation, which makes the
 * prefix enumerable in the two ways that get asked for: everything this session
 * produced, and everything this turn produced. The turn segment falls back to the
 * job id rather than being omitted, so an artifact is never written directly under
 * a session prefix where a later listing would read it as a turn.
 *
 * Falls back to the job layout for non-conversational callers — a pipeline node or
 * a direct API call has no session to group under.
 */
function mediaArtifactKey(
    tenantId: string,
    jobId: string,
    fileName: string,
    scope?: MediaArtifactScope,
): string {
    if (scope?.sessionId) {
        const turn = scope.turnId ?? jobId;
        return `models/${tenantId}/sessions/${scope.sessionId}/turns/${turn}/media/${fileName}`;
    }
    return `models/${tenantId}/jobs/${jobId}/media/${fileName}`;
}

/**
 * Read back a payload that `storePayload` put in S3.
 *
 * The counterpart the offload shipped without. `storePayload` was called from
 * `createJob` and `markSucceeded`, and the RESULT side needs no in-process read —
 * a caller receives it through {@link presignPayload}. The REQUEST side does: the
 * worker has to hold the actual request to run it. Until the API was given
 * `MODELS_ASYNC_OUTPUT_BUCKET` no request was ever offloaded, so nothing exercised
 * the gap; the first oversized request then failed with "has no stored invoke
 * request" while its bytes sat in S3 under the job's `requestRef`.
 *
 * Read straight through the S3 client rather than over a presigned URL: this runs
 * inside the worker, which already holds read/write on the bucket, and a signed
 * round trip would add a second failure mode for no gain.
 */
export async function loadPayload(ref: PayloadRef): Promise<Record<string, unknown>> {
    const response = await s3.send(
        new GetObjectCommand({ Bucket: ref.bucket, Key: ref.key }),
    );
    const body = await response.Body?.transformToString();
    if (!body) {
        throw new Error(
            `Offloaded payload s3://${ref.bucket}/${ref.key} is empty; cannot execute`,
        );
    }
    return JSON.parse(body) as Record<string, unknown>;
}

export async function storeMediaArtifact(
    tenantId: string,
    jobId: string,
    fileName: string,
    body: Buffer,
    contentType: string | null,
    scope?: MediaArtifactScope,
): Promise<MediaArtifactRef | null> {
    if (!BUCKET) {
        logger.error('Generated media cannot be offloaded: no output bucket configured', {
            jobId,
            fileName,
            sizeBytes: body.length,
        });
        return null;
    }

    const key = mediaArtifactKey(tenantId, jobId, fileName, scope);

    await s3.send(
        new PutObjectCommand({
            Bucket: BUCKET,
            Key: key,
            Body: body,
            ...(contentType ? { ContentType: contentType } : {}),
        }),
    );

    logger.info('Stored generated media artifact', {
        jobId,
        key,
        sizeBytes: body.length,
        contentType,
    });

    return { bucket: BUCKET, key, sizeBytes: body.length, contentType };
}

/** Where a generated artifact was stored. */
export interface MediaArtifactRef {
    bucket: string;
    key: string;
    sizeBytes: number;
    contentType: string | null;
}

/**
 * Mint a short-lived download URL for an offloaded payload.
 *
 * Presigned rather than proxied through the API: the payload is larger than the
 * inline limit for a reason, and API Gateway caps a response at 10 MB (Lambda at
 * 6 MB), so streaming it back through the handler would reintroduce a ceiling on
 * the very results this exists to carry.
 *
 * Signed with `@smithy/signature-v4`, which this package already depends on and
 * already uses for its service-to-service calls, rather than with
 * `@aws-sdk/s3-request-presigner`. The presigner package resolves a newer
 * `@smithy/types` than the DynamoDB client here does, and two copies of those types
 * in one tree make every `DynamoDBDocumentClient.send` call fail to typecheck.
 * SigV4 query signing is a dozen lines and costs no new dependency.
 */
export async function presignPayload(
    ref: PayloadRef,
): Promise<{ url: string; expiresAt: string; sizeBytes: number }> {
    // `||` so an empty-string AWS_REGION (as CI sets) falls back too, matching
    // infra/integration-client.ts.
    const region = process.env.AWS_REGION || 'us-east-1';
    const host = `${ref.bucket}.s3.${region}.amazonaws.com`;

    const signer = new SignatureV4({
        service: 's3',
        region,
        credentials: defaultProvider(),
        sha256: Sha256,
        // S3 requires the URI to stay un-normalized: a key legitimately contains
        // slashes and must not be collapsed or re-encoded.
        uriEscapePath: false,
    });

    const signed = await signer.presign(
        new HttpRequest({
            method: 'GET',
            protocol: 'https:',
            hostname: host,
            // Keys are `models/{tenantId}/jobs/{jobId}/{kind}.json` — each segment
            // is encoded, but the separators are preserved.
            path: `/${ref.key.split('/').map(encodeURIComponent).join('/')}`,
            // S3 verifies a presigned URL against `UNSIGNED-PAYLOAD`. Omit this and
            // the signer hashes the (empty) body instead, which produces a
            // well-formed URL that S3 answers `SignatureDoesNotMatch` — verified
            // against live S3, where every other variant 403s and this one is the
            // only 200.
            headers: { host, 'x-amz-content-sha256': UNSIGNED_PAYLOAD },
        }),
        { expiresIn: RESULT_URL_TTL_SECONDS },
    );

    const query = Object.entries(signed.query ?? {})
        .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
        .join('&');

    return {
        url: `https://${host}${signed.path}?${query}`,
        expiresAt: new Date(Date.now() + RESULT_URL_TTL_SECONDS * 1000).toISOString(),
        sizeBytes: ref.sizeBytes,
    };
}
