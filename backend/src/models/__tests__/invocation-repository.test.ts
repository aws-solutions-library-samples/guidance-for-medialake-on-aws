/**
 * Unit tests for the invocation repository (DynamoDB adapter).
 *
 * Uses @aws-sdk/client-mock to mock DynamoDB operations.
 * Tests invocation record writing with TTL, job creation with sweep-index keys,
 * and job status updates.
 *
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import { DynamoDBDocumentClient, PutCommand, GetCommand, UpdateCommand, QueryCommand } from '@aws-sdk/lib-dynamodb';
import type { InvocationRecord, JobRecord } from '../infra/invocation-repository.js';

// ── Mock setup ────────────────────────────────────────────────────────

const ddbMock = mockClient(DynamoDBDocumentClient);

process.env.MODELS_INVOCATIONS_TABLE_NAME = 'test-invocations-table';

const {
    writeInvocationRecord,
    createJob,
    getJob,
    markProcessing,
    markSucceeded,
    listInvocationsPage,
    InvalidCursorError,
    invocationRecordExists,
    InvocationLookupIncompleteError,
    markFailed,
    JobTransitionError,
} = await import('../infra/invocation-repository.js');

/** Encode a start key the way the repository hands cursors out. */
const encodeCursor = (key: Record<string, unknown>) =>
    Buffer.from(JSON.stringify(key)).toString('base64url');

// ── Fixtures ──────────────────────────────────────────────────────────

const TENANT_ID = 'tenant-abc';

const sampleInvocation: InvocationRecord = {
    tenantId: TENANT_ID,
    invocationId: 'inv-001',
    logicalModelId: 'media-analysis-default',
    provider: 'bedrock',
    providerModelId: 'anthropic.claude-3-5-sonnet',
    aliasId: null,
    routeIndex: null,
    region: 'us-east-1',
    invocationType: 'chat',
    mode: 'sync',
    usage: { inputTokens: 100, outputTokens: 50 },
    cost: { totalCost: 0.002, currency: 'USD' },
    latencyMs: 1200,
    retryCount: 0,
    routesTried: [],
    status: 'success',
    errorCode: null,
    executedAt: '2025-01-15T10:30:00Z',
};

const sampleJob: JobRecord = {
    tenantId: TENANT_ID,
    jobId: 'job-001',
    userId: 'user-1',
    aliasId: null,
    routeIndex: null,
    logicalModelId: 'image-gen-default',
    provider: 'bedrock',
    providerModelId: 'stability.stable-diffusion-xl',
    invocationType: 'image_generation',
    status: 'queued',
    requestPayload: { prompt: 'A sunset over mountains' },
    result: null,
    mediaOutputs: null,
    timing: {
        queuedAt: '2025-01-15T10:30:00Z',
        startedAt: null,
        completedAt: null,
    },
    processingDeadline: null,
    deadlineAt: '2099-01-01T00:00:00.000Z',
    pollGeneration: 0,
    cost: null,
};

// ── Tests ─────────────────────────────────────────────────────────────

describe('InvocationRepository', () => {
    beforeEach(() => {
        ddbMock.reset();
        vi.useFakeTimers();
        vi.setSystemTime(new Date('2025-01-15T12:00:00Z'));
    });

    describe('writeInvocationRecord', () => {
        it('writes record with correct PK/SK and 7-day TTL', async () => {
            ddbMock.on(PutCommand).resolves({});

            await writeInvocationRecord(sampleInvocation);

            const call = ddbMock.commandCalls(PutCommand)[0];
            const item = call.args[0].input.Item;

            expect(item?.PK).toBe(`TENANT#${TENANT_ID}`);
            expect(item?.SK).toBe(`INV#${sampleInvocation.executedAt}#${sampleInvocation.invocationId}`);
            expect(item?.entityType).toBe('Invocation');

            // TTL should be ~7 days from now
            const nowEpoch = Math.floor(Date.now() / 1000);
            const sevenDays = 7 * 24 * 60 * 60;
            expect(item?.ttl).toBe(nowEpoch + sevenDays);
        });

        it('includes all invocation fields in the item', async () => {
            ddbMock.on(PutCommand).resolves({});

            await writeInvocationRecord(sampleInvocation);

            const call = ddbMock.commandCalls(PutCommand)[0];
            const item = call.args[0].input.Item;
            expect(item?.logicalModelId).toBe('media-analysis-default');
            expect(item?.provider).toBe('bedrock');
            expect(item?.usage).toEqual({ inputTokens: 100, outputTokens: 50 });
        });
    });

    describe('createJob', () => {
        it('writes job with correct PK/SK and no GSI1 keys', async () => {
            ddbMock.on(PutCommand).resolves({});

            await createJob(sampleJob);

            const call = ddbMock.commandCalls(PutCommand)[0];
            const item = call.args[0].input.Item;

            expect(item?.PK).toBe(`TENANT#${TENANT_ID}`);
            expect(item?.SK).toBe('JOB#job-001');
            expect(item).not.toHaveProperty('GSI1PK');
            expect(item).not.toHaveProperty('GSI1SK');
            expect(item?.pollGeneration).toBe(0);
            expect(item?.entityType).toBe('Job');
        });

        it('sets 90-day TTL', async () => {
            ddbMock.on(PutCommand).resolves({});

            await createJob(sampleJob);

            const call = ddbMock.commandCalls(PutCommand)[0];
            const item = call.args[0].input.Item;
            const nowEpoch = Math.floor(Date.now() / 1000);
            const ninetyDays = 90 * 24 * 60 * 60;
            expect(item?.ttl).toBe(nowEpoch + ninetyDays);
        });
    });

    describe('getJob', () => {
        it('returns job when found', async () => {
            ddbMock.on(GetCommand).resolves({ Item: sampleJob });

            const result = await getJob(TENANT_ID, 'job-001');
            expect(result).toEqual(sampleJob);

            const call = ddbMock.commandCalls(GetCommand)[0];
            expect(call.args[0].input.Key).toEqual({
                PK: `TENANT#${TENANT_ID}`,
                SK: 'JOB#job-001',
            });
        });

        it('returns null when job not found', async () => {
            ddbMock.on(GetCommand).resolves({ Item: undefined });

            const result = await getJob(TENANT_ID, 'nonexistent');
            expect(result).toBeNull();
        });
    });

    describe('job status transitions', () => {
        it('updates status without any GSI1 key', async () => {
            ddbMock.on(UpdateCommand).resolves({
                Attributes: { ...sampleJob, status: 'processing' },
            });

            const result = await markProcessing(TENANT_ID, 'job-001');

            const call = ddbMock.commandCalls(UpdateCommand)[0];
            const input = call.args[0].input;

            expect(input.Key).toEqual({
                PK: `TENANT#${TENANT_ID}`,
                SK: 'JOB#job-001',
            });
            expect(input.ExpressionAttributeValues?.[':status']).toBe('processing');
            expect(input.ExpressionAttributeValues).not.toHaveProperty(':gsi1pk');
            expect(JSON.stringify(input.ExpressionAttributeNames)).not.toContain('GSI1');
            expect(result?.status).toBe('processing');
        });

        it('merges additional update fields', async () => {
            const completedJob = {
                ...sampleJob,
                status: 'succeeded' as const,
                result: { url: 's3://bucket/image.png' },
            };
            ddbMock.on(UpdateCommand).resolves({ Attributes: completedJob });

            await markSucceeded(TENANT_ID, 'job-001', {
                result: { url: 's3://bucket/image.png' },
            });

            const call = ddbMock.commandCalls(UpdateCommand)[0];
            const input = call.args[0].input;
            expect(input.ExpressionAttributeValues?.[':result']).toEqual({ url: 's3://bucket/image.png' });
            expect(input.UpdateExpression).toContain('#result = :result');
        });
    });
});


/**
 * The cursor round-trips through the client, so it is untrusted input that ends
 * up as a DynamoDB `ExclusiveStartKey`. Passing it through raw meant a truncated
 * cursor was a 500 from `JSON.parse`, and a hand-edited one chose the start key.
 */
describe('a pagination cursor is untrusted input', () => {
    beforeEach(() => {
        ddbMock.reset();
        ddbMock.on(QueryCommand).resolves({ Items: [], LastEvaluatedKey: undefined });
    });

    const valid = () => encodeCursor({ PK: `TENANT#${TENANT_ID}`, SK: 'INV#2025-01-15T10:30:00Z#inv-1' });

    it('accepts a cursor it issued itself', async () => {
        await expect(listInvocationsPage(TENANT_ID, { cursor: valid() })).resolves.toEqual({
            items: [],
            cursor: null,
        });
    });

    it.each([
        ['not base64url-encoded JSON', 'not-a-cursor'],
        ['a JSON scalar rather than an object', Buffer.from('"nope"').toString('base64url')],
        ['a JSON array', Buffer.from('[]').toString('base64url')],
        ['JSON null', Buffer.from('null').toString('base64url')],
    ])('rejects a cursor that is %s', async (_label, cursor) => {
        await expect(listInvocationsPage(TENANT_ID, { cursor })).rejects.toThrow(InvalidCursorError);
    });

    it("rejects a cursor pointed at another tenant's partition", async () => {
        // DynamoDB would refuse the mismatch against the key condition, but as a
        // ValidationException — a 500. Relying on the service to catch a tenancy
        // violation is not a boundary.
        const crafted = encodeCursor({ PK: 'TENANT#someone-else', SK: 'INV#2025-01-15T10:30:00Z#inv-1' });
        await expect(listInvocationsPage(TENANT_ID, { cursor: crafted })).rejects.toThrow(
            /does not belong to this tenant/,
        );
    });

    it('rejects a cursor pointed at a different entity in the same partition', async () => {
        const crafted = encodeCursor({ PK: `TENANT#${TENANT_ID}`, SK: 'JOB#job-001' });
        await expect(listInvocationsPage(TENANT_ID, { cursor: crafted })).rejects.toThrow(
            /is not an invocation key/,
        );
    });

    it('passes through only PK and SK, never smuggled attributes', async () => {
        const crafted = encodeCursor({
            PK: `TENANT#${TENANT_ID}`,
            SK: 'INV#2025-01-15T10:30:00Z#inv-1',
            GSI1PK: 'injected',
        });
        await listInvocationsPage(TENANT_ID, { cursor: crafted });
        const input = ddbMock.commandCalls(QueryCommand)[0].args[0].input;
        expect(Object.keys(input.ExclusiveStartKey ?? {}).sort()).toEqual(['PK', 'SK']);
    });

    it('bounds the page size for a non-HTTP caller', async () => {
        // The route rejects an out-of-range limit so an API caller gets a signal;
        // this clamp keeps a programmatic caller's mistake from becoming an
        // unbounded read of the whole partition.
        await listInvocationsPage(TENANT_ID, { limit: 100_000 });
        expect(ddbMock.commandCalls(QueryCommand)[0].args[0].input.Limit).toBe(200);
    });

    it('bounds a nonsensical page size', async () => {
        await listInvocationsPage(TENANT_ID, { limit: 0 });
        expect(ddbMock.commandCalls(QueryCommand)[0].args[0].input.Limit).toBe(50);
    });
});

describe('invocationRecordExists', () => {
    beforeEach(() => {
        ddbMock.reset();
        vi.useFakeTimers();
        vi.setSystemTime(new Date('2025-01-15T12:00:00.000Z'));
    });

    it('queries a time window from the job queue time to now, without Limit', async () => {
        ddbMock.on(QueryCommand).resolves({ Items: [] });

        await invocationRecordExists(TENANT_ID, 'job-1', { since: '2025-01-15T11:00:00.000Z' });

        const input = ddbMock.commandCalls(QueryCommand)[0].args[0].input;
        expect(input.KeyConditionExpression).toBe('PK = :pk AND SK BETWEEN :from AND :to');
        // Five minutes of clock-skew slack on each side.
        expect(input.ExpressionAttributeValues?.[':from']).toBe('INV#2025-01-15T10:55:00.000Z');
        expect(input.ExpressionAttributeValues?.[':to']).toBe('INV#2025-01-15T12:05:00.000Z\uffff');
        expect(input.FilterExpression).toBe('invocationId = :id');
        expect(input.Limit).toBeUndefined();
    });

    it('finds the record past ten older invocations by following pages', async () => {
        // `Limit: 1` before the filter examined only the oldest row in the
        // partition, so a record behind other invocations was never found.
        ddbMock
            .on(QueryCommand)
            .resolvesOnce({ Items: [], LastEvaluatedKey: { PK: 'p', SK: 'INV#a' } })
            .resolvesOnce({ Items: [], LastEvaluatedKey: { PK: 'p', SK: 'INV#b' } })
            .resolvesOnce({ Items: [{ invocationId: 'job-1' }] });

        await expect(
            invocationRecordExists(TENANT_ID, 'job-1', { since: '2025-01-15T11:00:00.000Z' }),
        ).resolves.toBe(true);
        const calls = ddbMock.commandCalls(QueryCommand).map((c) => c.args[0].input);
        expect(calls).toHaveLength(3);
        expect(calls[2].ExclusiveStartKey).toEqual({ PK: 'p', SK: 'INV#b' });
    });

    it('returns false only after reaching the end of the window', async () => {
        ddbMock
            .on(QueryCommand)
            .resolvesOnce({ Items: [], LastEvaluatedKey: { PK: 'p', SK: 'INV#a' } })
            .resolvesOnce({ Items: [] });

        await expect(invocationRecordExists(TENANT_ID, 'job-1')).resolves.toBe(false);
        expect(ddbMock.commandCalls(QueryCommand)).toHaveLength(2);
    });

    it('falls back to the record TTL window when the queue time is unknown', async () => {
        ddbMock.on(QueryCommand).resolves({ Items: [] });

        await invocationRecordExists(TENANT_ID, 'job-1', { since: null });

        const input = ddbMock.commandCalls(QueryCommand)[0].args[0].input;
        expect(input.ExpressionAttributeValues?.[':from']).toBe('INV#2025-01-08T12:00:00.000Z');
    });

    it('throws rather than answering "no record" when the page budget runs out', async () => {
        ddbMock.on(QueryCommand).resolves({ Items: [], LastEvaluatedKey: { PK: 'p', SK: 'INV#x' } });

        await expect(invocationRecordExists(TENANT_ID, 'job-1', { maxPages: 3 })).rejects.toBeInstanceOf(
            InvocationLookupIncompleteError,
        );
        expect(ddbMock.commandCalls(QueryCommand)).toHaveLength(3);
    });
});

describe('markFailed lease guard', () => {
    beforeEach(() => {
        ddbMock.reset();
        vi.useFakeTimers();
        vi.setSystemTime(new Date('2025-01-15T12:00:00.000Z'));
    });

    it('conditions the write on an expired lease when asked', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: { jobId: 'job-1', status: 'failed' } });

        await markFailed(TENANT_ID, 'job-1', { code: 'X', message: 'y' }, { onlyIfLeaseExpired: true });

        const input = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        expect(input.ConditionExpression).toContain(
            '(attribute_not_exists(#leaseUntil) OR #leaseUntil < :leaseNow)',
        );
        expect(input.ExpressionAttributeValues?.[':leaseNow']).toBe('2025-01-15T12:00:00.000Z');
        expect(input.UpdateExpression).toContain('REMOVE #leaseUntil');
    });

    it('reports a live lease as `leased`', async () => {
        ddbMock.on(UpdateCommand).rejects(
            Object.assign(new Error('conditional'), { name: 'ConditionalCheckFailedException' }),
        );
        ddbMock.on(GetCommand).resolves({
            Item: { ...sampleJob, status: 'processing', leaseUntil: '2025-01-15T12:10:00.000Z' },
        });

        const error = await markFailed(
            TENANT_ID,
            'job-1',
            { code: 'X', message: 'y' },
            { onlyIfLeaseExpired: true },
        ).catch((e: unknown) => e);

        expect(error).toBeInstanceOf(JobTransitionError);
        expect((error as InstanceType<typeof JobTransitionError>).reason).toBe('leased');
    });

    it('leaves the lease unchecked for other callers', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: {} });

        await markFailed(TENANT_ID, 'job-1', { code: 'X', message: 'y' });

        const input = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        expect(input.ConditionExpression).not.toContain('leaseUntil');
    });
});
