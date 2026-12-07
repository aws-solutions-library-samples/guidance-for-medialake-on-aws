/**
 * Tests for oversized job payload handling and stale-job reporting.
 *
 * The offload closes a bug that had already shipped: job results were written
 * inline with no size guard, so a payload over DynamoDB's 400 KB item limit failed
 * the write — and for a result that happens AFTER the provider has been paid. The
 * money was spent, the answer existed, and it was dropped.
 *
 * The guard lives at the repository boundary, so it covers every job type. The
 * batch case below is the proof: nothing in the batch path knows this exists.
 *
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import { DynamoDBDocumentClient, PutCommand, UpdateCommand } from '@aws-sdk/lib-dynamodb';
import { S3Client, PutObjectCommand, GetObjectCommand } from '@aws-sdk/client-s3';

const ddbMock = mockClient(DynamoDBDocumentClient);
const s3Mock = mockClient(S3Client);

process.env.MODELS_INVOCATIONS_TABLE_NAME = 'test-invocations-table';
process.env.MODELS_ASYNC_OUTPUT_BUCKET = 'test-async-output';
// Static test credentials so the SigV4 presigner's defaultProvider() resolves
// deterministically. The presignPayload tests only assert the URL SHAPE (a
// complete AWS4-HMAC-SHA256 signature and preserved key separators), not a real
// signature, so any credentials suffice — but without them defaultProvider walks
// the ambient chain, which is populated on a developer machine and EMPTY on the
// CI runner, where it threw `CredentialsProviderError: Could not load credentials
// from any providers`. Set before the module import below so the signer sees them.
process.env.AWS_REGION = process.env.AWS_REGION || 'us-east-1';
process.env.AWS_ACCESS_KEY_ID = 'AKIAIOSFODNN7EXAMPLE';
process.env.AWS_SECRET_ACCESS_KEY = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY';

const { createJob, markSucceeded } = await import('../../infra/invocation-repository.js');
const { OFFLOAD_THRESHOLD_BYTES, storeMediaArtifact, loadPayload } = await import(
    '../../infra/job-payload-store.js'
);
const { effectiveJobStatus } = await import('../../domain/job-status.js');

const TENANT_ID = 't-1';
const JOB_ID = 'job-1';

/** A payload that serializes to just over the given size. */
function payloadOfSize(bytes: number): Record<string, unknown> {
    return { blob: 'x'.repeat(bytes) };
}

const baseJob = {
    tenantId: TENANT_ID,
    jobId: JOB_ID,
    userId: 'u-1',
    logicalModelId: 'm',
    aliasId: null,
    routeIndex: null,
    provider: 'bedrock',
    providerModelId: 'pm',
    invocationType: 'chat' as const,
    status: 'queued' as const,
    requestPayload: {},
    result: null,
    mediaOutputs: null,
    timing: { queuedAt: '2025-01-15T10:30:00Z', startedAt: null, completedAt: null },
    processingDeadline: null,
    deadlineAt: '2099-01-01T00:00:00.000Z',
    pollGeneration: 0,
    cost: null,
};

beforeEach(() => {
    ddbMock.reset();
    s3Mock.reset();
    ddbMock.on(PutCommand).resolves({});
    ddbMock.on(UpdateCommand).resolves({ Attributes: {} });
    s3Mock.on(PutObjectCommand).resolves({});
});

// ── Requests ──────────────────────────────────────────────────────────

describe('request offload', () => {
    it('keeps a small request inline', async () => {
        await createJob({ ...baseJob, requestPayload: { prompt: 'hello' } });

        expect(s3Mock.commandCalls(PutObjectCommand)).toHaveLength(0);
        const item = ddbMock.commandCalls(PutCommand)[0].args[0].input.Item;
        expect(item?.requestPayload).toEqual({ prompt: 'hello' });
        expect(item?.requestRef).toBeUndefined();
    });

    it('offloads a request over the threshold', async () => {
        await createJob({
            ...baseJob,
            requestPayload: payloadOfSize(OFFLOAD_THRESHOLD_BYTES + 1000),
        });

        expect(s3Mock.commandCalls(PutObjectCommand)).toHaveLength(1);
        const item = ddbMock.commandCalls(PutCommand)[0].args[0].input.Item;
        // The body is replaced by a pointer, so the item stays well inside the
        // 400 KB cap regardless of how large the request was.
        expect(item?.requestPayload).toEqual({});
        expect(item?.requestRef).toMatchObject({ bucket: 'test-async-output' });
    });

    it('writes under a tenant-scoped key', async () => {
        // Matches the prefix the bucket policy confines by aws:PrincipalTag/TenantId.
        await createJob({
            ...baseJob,
            requestPayload: payloadOfSize(OFFLOAD_THRESHOLD_BYTES + 10),
        });

        const key = s3Mock.commandCalls(PutObjectCommand)[0].args[0].input.Key;
        expect(key).toBe(`tenants/${TENANT_ID}/jobs/${JOB_ID}/request.json`);
    });
});

// ── Reading an offloaded request back ─────────────────────────────────
//
// The write side shipped without a reader. Nothing exercised it while the API
// lacked MODELS_ASYNC_OUTPUT_BUCKET — no request was ever offloaded — and the
// first oversized one then failed with "has no stored invoke request" while its
// bytes sat in S3 under the job's requestRef.

describe('loadPayload', () => {
    const ref = {
        bucket: 'test-async-output',
        key: `tenants/${TENANT_ID}/jobs/${JOB_ID}/request.json`,
        sizeBytes: 519849,
        contentType: 'application/json',
    };

    it('returns the payload that storePayload wrote', async () => {
        const stored = { request: { mode: 'chat', prompt: 'partition this' } };
        s3Mock.on(GetObjectCommand).resolves({
            Body: { transformToString: async () => JSON.stringify(stored) },
        } as never);

        await expect(loadPayload(ref)).resolves.toEqual(stored);

        const call = s3Mock.commandCalls(GetObjectCommand)[0].args[0].input;
        expect(call.Bucket).toBe(ref.bucket);
        expect(call.Key).toBe(ref.key);
    });

    it('fails loudly on an empty object rather than returning nothing', async () => {
        // An empty body would otherwise reach the processor as "no request" — the
        // very error this path exists to prevent, with the cause one level further
        // away.
        s3Mock.on(GetObjectCommand).resolves({
            Body: { transformToString: async () => '' },
        } as never);

        await expect(loadPayload(ref)).rejects.toThrow(/is empty; cannot execute/);
    });
});

// ── Generated media ───────────────────────────────────────────────────

describe('media artifact keys', () => {
    // Generated bytes NEVER go in the job record: a PNG puts the
    // UpdateExpression past its size limit, and because that is the terminal
    // write the job cannot even reach a terminal state — it reads as stuck in
    // processing until the deadline sweeper fails it, after the provider billed.
    const bytes = Buffer.from('not-really-a-png');

    it('scopes an agent artifact by session and turn', async () => {
        await storeMediaArtifact(TENANT_ID, JOB_ID, 'image-0.png', bytes, 'image/png', {
            sessionId: 's-9',
            turnId: 't-4',
        });

        const key = s3Mock.commandCalls(PutObjectCommand)[0].args[0].input.Key;
        expect(key).toBe(`tenants/${TENANT_ID}/sessions/s-9/turns/t-4/media/image-0.png`);
    });

    it('falls back to the job id for the turn so nothing lands directly under a session', async () => {
        await storeMediaArtifact(TENANT_ID, JOB_ID, 'image-0.png', bytes, 'image/png', {
            sessionId: 's-9',
        });

        const key = s3Mock.commandCalls(PutObjectCommand)[0].args[0].input.Key;
        expect(key).toBe(`tenants/${TENANT_ID}/sessions/s-9/turns/${JOB_ID}/media/image-0.png`);
    });

    it('keeps the job layout for a caller with no session', async () => {
        // A pipeline node or a direct API call has no conversation to group under.
        await storeMediaArtifact(TENANT_ID, JOB_ID, 'image-0.png', bytes, 'image/png');

        const key = s3Mock.commandCalls(PutObjectCommand)[0].args[0].input.Key;
        expect(key).toBe(`tenants/${TENANT_ID}/jobs/${JOB_ID}/media/image-0.png`);
    });

    it('stays tenant-first in every layout, so one bucket policy still confines it', async () => {
        await storeMediaArtifact(TENANT_ID, JOB_ID, 'image-0.png', bytes, 'image/png', {
            sessionId: 's-9',
            turnId: 't-4',
        });

        const key = s3Mock.commandCalls(PutObjectCommand)[0].args[0].input.Key;
        expect(key?.startsWith(`tenants/${TENANT_ID}/`)).toBe(true);
    });
});

// ── Results ───────────────────────────────────────────────────────────

describe('result offload', () => {
    it('keeps a small result inline', async () => {
        await markSucceeded(TENANT_ID, JOB_ID, { result: { text: 'hi' } });

        expect(s3Mock.commandCalls(PutObjectCommand)).toHaveLength(0);
        const values = ddbMock.commandCalls(UpdateCommand)[0].args[0].input
            .ExpressionAttributeValues;
        expect(values?.[':result']).toEqual({ text: 'hi' });
    });

    it('offloads a result over the threshold instead of failing the write', async () => {
        await markSucceeded(TENANT_ID, JOB_ID, {
            result: payloadOfSize(OFFLOAD_THRESHOLD_BYTES + 5000),
        });

        expect(s3Mock.commandCalls(PutObjectCommand)).toHaveLength(1);
        const values = ddbMock.commandCalls(UpdateCommand)[0].args[0].input
            .ExpressionAttributeValues;
        expect(values?.[':result']).toBeNull();
        expect(values?.[':resultRef']).toMatchObject({
            key: `tenants/${TENANT_ID}/jobs/${JOB_ID}/result.json`,
        });
    });

    it('survives a result larger than the whole DynamoDB item limit', async () => {
        // 400 KB is the hard item cap; this is comfortably past it and must still
        // succeed, because the provider has already been paid for this answer.
        await expect(
            markSucceeded(TENANT_ID, JOB_ID, { result: payloadOfSize(600 * 1024) }),
        ).resolves.not.toThrow();
    });

    it('covers a BATCH result too, because the guard is at the boundary', async () => {
        // Nothing in the batch path knows the offload exists — which is the point of
        // putting it in the repository rather than in a processor. This was a live
        // bug for batch and embed before the async work started.
        await markSucceeded(TENANT_ID, 'batch-job', {
            result: { outputs: Array.from({ length: 100 }, () => payloadOfSize(5000)) },
        });

        expect(s3Mock.commandCalls(PutObjectCommand)).toHaveLength(1);
    });

    it('respects an explicit reference from the caller', async () => {
        await markSucceeded(TENANT_ID, JOB_ID, {
            result: null,
            resultRef: { bucket: 'b', key: 'k', sizeBytes: 1, contentType: 'application/json' },
        });

        expect(s3Mock.commandCalls(PutObjectCommand)).toHaveLength(0);
    });
});

// ── Stale jobs ────────────────────────────────────────────────────────

// ── Presigning ────────────────────────────────────────────────────────

describe('presignPayload', () => {
    // The UNSIGNED-PAYLOAD requirement itself is NOT observable here: the signer
    // folds the header into the canonical payload hash and hoists it out of
    // SignedHeaders, so a correct and an incorrect URL differ only in the
    // signature. Verified against live S3 instead — without it every variant 403s
    // with `SignatureDoesNotMatch`, and with it the object downloads. What is
    // checkable here is that the URL is a complete SigV4 GET, which is what broke
    // when the header was absent.
    it('mints a complete SigV4 query signature', async () => {
        const { presignPayload } = await import('../../infra/job-payload-store.js');

        const { url, expiresAt, sizeBytes } = await presignPayload({
            bucket: 'test-async-output',
            key: 'tenants/t-1/sessions/s-9/turns/t-4/media/image-0.png',
            sizeBytes: 1024,
            contentType: 'image/png',
        });

        const params = new URL(url).searchParams;
        expect(params.get('X-Amz-Algorithm')).toBe('AWS4-HMAC-SHA256');
        expect(params.get('X-Amz-Signature')).toMatch(/^[0-9a-f]{64}$/);
        expect(params.get('X-Amz-Expires')).toBe('900');
        expect(sizeBytes).toBe(1024);
        expect(Date.parse(expiresAt)).toBeGreaterThan(Date.now());
    });

    it('preserves key separators while encoding each segment', async () => {
        const { presignPayload } = await import('../../infra/job-payload-store.js');

        const { url } = await presignPayload({
            bucket: 'test-async-output',
            key: 'tenants/t-1/sessions/s-9/turns/t-4/media/image-0.png',
            sizeBytes: 1024,
            contentType: 'image/png',
        });

        expect(new URL(url).pathname).toBe(
            '/tenants/t-1/sessions/s-9/turns/t-4/media/image-0.png',
        );
    });
});

describe('effectiveJobStatus', () => {
    const now = Date.parse('2025-01-15T12:00:00Z');

    it('leaves a terminal status alone', () => {
        const past = '2025-01-15T11:00:00Z';
        expect(effectiveJobStatus({ status: 'succeeded', deadlineAt: past }, now).status).toBe(
            'succeeded',
        );
        expect(effectiveJobStatus({ status: 'failed', deadlineAt: past }, now).status).toBe(
            'failed',
        );
    });

    it('leaves a job inside its deadline alone', () => {
        expect(
            effectiveJobStatus(
                { status: 'processing', deadlineAt: '2025-01-15T12:10:00Z' },
                now,
            ).status,
        ).toBe('processing');
    });

    it('reports a job past its deadline as failed, not queued', () => {
        // The old rule said `queued`, which promised re-processing that nothing
        // performs — so a pipeline had no signal until its own task timeout fired.
        const result = effectiveJobStatus(
            { status: 'processing', deadlineAt: '2025-01-15T11:00:00Z' },
            now,
        );

        expect(result.status).toBe('failed');
        expect(result.error?.code).toBe('JOB_TIMEOUT');
    });

    it('applies to a queued job that was never picked up', () => {
        expect(
            effectiveJobStatus({ status: 'queued', deadlineAt: '2025-01-15T11:00:00Z' }, now)
                .status,
        ).toBe('failed');
    });

    it('reports a job a worker still holds as running, even past its deadline', () => {
        // A live lease is proof of a live worker: the sweeper skips such a job, so a
        // read must not report it failed either.
        expect(
            effectiveJobStatus(
                {
                    status: 'processing',
                    deadlineAt: '2025-01-15T11:00:00Z',
                    leaseUntil: '2025-01-15T12:05:00Z',
                },
                now,
            ).status,
        ).toBe('processing');
    });

    it('fails a job past its deadline whose lease has expired', () => {
        const result = effectiveJobStatus(
            {
                status: 'processing',
                deadlineAt: '2025-01-15T11:00:00Z',
                leaseUntil: '2025-01-15T11:55:00Z',
            },
            now,
        );
        expect(result.status).toBe('failed');
        expect(result.error?.code).toBe('JOB_TIMEOUT');
    });

    it('still fails a queued job past its deadline with no lease', () => {
        expect(
            effectiveJobStatus(
                { status: 'queued', deadlineAt: '2025-01-15T11:00:00Z', leaseUntil: null },
                now,
            ).status,
        ).toBe('failed');
    });

    it('ignores an unparseable deadline rather than failing the job', () => {
        expect(
            effectiveJobStatus({ status: 'processing', deadlineAt: 'not-a-date' }, now).status,
        ).toBe('processing');
    });
});

// ── Provider numbers ──────────────────────────────────────────────────

describe('unsafe numbers in a result', () => {
    // Providers return identifiers as bare JSON numbers. fal's video endpoints
    // report a seed like 7874757761100873000, past Number.MAX_SAFE_INTEGER, and
    // the DynamoDB document client refuses it rather than lose precision quietly.
    // Observed live: an animatediff clip generated, was billed, had its artifact
    // stored in S3, then the job failed with "succeeded but its result could not
    // be persisted" — paid for and discarded.
    const UNSAFE = 7874757761100873000;

    it('stores an oversized provider seed as digits rather than failing the write', async () => {
        await createJob(baseJob);
        await markSucceeded(TENANT_ID, JOB_ID, { result: { seed: UNSAFE, videoCount: 1 } });

        const calls = ddbMock.commandCalls(UpdateCommand);
        const values = calls[calls.length - 1].args[0].input.ExpressionAttributeValues ?? {};
        const result = Object.values(values).find(
            (v) => v && typeof v === 'object' && 'seed' in (v as object),
        ) as Record<string, unknown>;
        // A digit string, not a number: a number is precisely what DynamoDB
        // rejected. The digits are the nearest double's, since precision was
        // already lost when the provider's JSON was parsed.
        expect(typeof result.seed).toBe('string');
        expect(result.seed).toMatch(/^\d{19}$/);
    });

    it('leaves ordinary numbers alone', async () => {
        await createJob(baseJob);
        await markSucceeded(TENANT_ID, JOB_ID, {
            result: { videoCount: 1, seconds: 6, ratio: 1.5 },
        });

        const calls = ddbMock.commandCalls(UpdateCommand);
        const values = calls[calls.length - 1].args[0].input.ExpressionAttributeValues ?? {};
        const result = Object.values(values).find(
            (v) => v && typeof v === 'object' && 'videoCount' in (v as object),
        ) as Record<string, unknown>;
        expect(result.videoCount).toBe(1);
        expect(result.seconds).toBe(6);
        expect(result.ratio).toBe(1.5);
    });

    it('reaches into media outputs too, where a seed also lands', async () => {
        await createJob(baseJob);
        await markSucceeded(TENANT_ID, JOB_ID, {
            result: { videoCount: 1 },
            mediaOutputs: [{ index: 0, seed: UNSAFE, sizeBytes: 1024 }],
        });

        const calls = ddbMock.commandCalls(UpdateCommand);
        const values = calls[calls.length - 1].args[0].input.ExpressionAttributeValues ?? {};
        const outputs = Object.values(values).find((v) => Array.isArray(v)) as
            | Record<string, unknown>[]
            | undefined;
        expect(typeof outputs?.[0]?.seed).toBe('string');
        expect(outputs?.[0]?.sizeBytes).toBe(1024);
    });
});
