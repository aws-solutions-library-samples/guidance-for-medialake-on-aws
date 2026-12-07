/**
 * Tests for the explicit job lifecycle transitions.
 *
 * These replace a generic bag-of-fields updater, and each assertion below pins a
 * defect that updater had in production:
 *
 *   - `queuedAt` was destroyed on every job, because the caller passed a whole
 *     `timing` map with an empty `queuedAt` and the write replaced the map;
 *   - a finished job could be moved back to `processing`, so an SQS redelivery
 *     re-ran a completed invocation and billed for it a second time;
 *   - an update against an unknown jobId created a partial phantom row.
 *
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import { DynamoDBDocumentClient, PutCommand, UpdateCommand, GetCommand } from '@aws-sdk/lib-dynamodb';

const ddbMock = mockClient(DynamoDBDocumentClient);

process.env.MODELS_INVOCATIONS_TABLE_NAME = 'test-invocations-table';

const {
    createJob,
    markProcessing,
    markSucceeded,
    markFailed,
    JobTransitionError,
    JobAlreadyExistsError,
} = await import('../../infra/invocation-repository.js');

const TENANT_ID = 'tenant-abc';
const JOB_ID = 'job-001';

/** A conditional-check failure, as the SDK reports it. */
function conditionalFailure(): Error {
    return Object.assign(new Error('The conditional request failed'), {
        name: 'ConditionalCheckFailedException',
    });
}

beforeEach(() => {
    ddbMock.reset();
});

// ── timing is merged, not replaced ────────────────────────────────────

describe('timing preservation', () => {
    it('sets startedAt through a nested path so queuedAt survives', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: {} });

        await markProcessing(TENANT_ID, JOB_ID, { startedAt: '2025-01-15T10:31:00Z' });

        const call = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        // A nested path touches ONE member. `SET #timing = :timing` would carry a
        // whole map and blank out whatever the caller left out — which is exactly
        // how every job in the table lost its queue time.
        expect(call.UpdateExpression).toContain('#timing.#t_startedAt = :t_startedAt');
        expect(call.UpdateExpression).not.toMatch(/#timing = /);
        expect(call.ExpressionAttributeValues).not.toHaveProperty(':timing');
        // queuedAt is never mentioned, so it cannot be overwritten.
        expect(JSON.stringify(call.ExpressionAttributeValues)).not.toContain('queuedAt');
    });

    it('sets completedAt on success without touching the other members', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: {} });

        await markSucceeded(TENANT_ID, JOB_ID, { completedAt: '2025-01-15T10:35:00Z' });

        const call = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        expect(call.UpdateExpression).toContain('#timing.#t_completedAt = :t_completedAt');
        expect(call.ExpressionAttributeValues?.[':t_completedAt']).toBe('2025-01-15T10:35:00Z');
    });

    it('defaults completedAt rather than leaving a finished job with none', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: {} });

        await markFailed(TENANT_ID, JOB_ID, { code: 'X', message: 'y' });

        const call = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        expect(call.ExpressionAttributeValues?.[':t_completedAt']).toBeTruthy();
    });
});

// ── Terminal-state guard ──────────────────────────────────────────────

describe('terminal state guard', () => {
    it('guards every transition against a job that already finished', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: {} });

        await markProcessing(TENANT_ID, JOB_ID);

        const call = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        expect(call.ConditionExpression).toContain('NOT #status IN');
        const values = JSON.stringify(call.ExpressionAttributeValues);
        expect(values).toContain('succeeded');
        expect(values).toContain('failed');
    });

    it('reports a finished job as already_terminal rather than re-running it', async () => {
        // The response to this is to do NOTHING. Re-running a completed job
        // invokes the provider a second time and bills for it, which is what an
        // unguarded write allowed on every SQS redelivery.
        ddbMock.on(UpdateCommand).rejects(conditionalFailure());
        ddbMock.on(GetCommand).resolves({ Item: { jobId: JOB_ID, status: 'succeeded' } });

        await expect(markProcessing(TENANT_ID, JOB_ID)).rejects.toMatchObject({
            name: 'JobTransitionError',
            reason: 'already_terminal',
        });
    });

    it('allows processing → processing, which the embedding re-drive depends on', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: {} });

        await markProcessing(TENANT_ID, JOB_ID, {
            providerInvocations: [
                {
                    itemIndex: 0,
                    itemId: 'i-0',
                    invocationArn: 'arn:aws:bedrock:::async-invoke/x',
                    outputS3Uri: 's3://b/k',
                    status: 'InProgress',
                },
            ],
        });

        const call = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        const values = JSON.stringify(call.ExpressionAttributeValues);
        // A video embed outlives one Lambda, so the worker re-drives its own
        // message and records fresh handles without the job leaving `processing`.
        expect(values).toContain('queued');
        expect(values).toContain('processing');
    });
});

// ── Phantom rows ──────────────────────────────────────────────────────

describe('existence guard', () => {
    it('requires the job to exist', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: {} });

        await markSucceeded(TENANT_ID, JOB_ID, { result: { ok: true } });

        const call = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        expect(call.ConditionExpression).toContain('attribute_exists(PK)');
    });

    it('reports a missing job distinctly from a finished one', async () => {
        // Distinct because the responses are opposite: a redelivery of a finished
        // job is expected and ignorable, a missing job is a defect.
        ddbMock.on(UpdateCommand).rejects(conditionalFailure());
        ddbMock.on(GetCommand).resolves({});

        await expect(markSucceeded(TENANT_ID, JOB_ID)).rejects.toMatchObject({
            name: 'JobTransitionError',
            reason: 'missing',
        });
    });

    it('propagates a non-conditional DynamoDB failure untouched', async () => {
        // A throughput or network failure is not a transition problem, and
        // dressing it up as one would hide a real outage.
        ddbMock.on(UpdateCommand).rejects(new Error('ProvisionedThroughputExceeded'));

        await expect(markProcessing(TENANT_ID, JOB_ID)).rejects.toThrow(
            'ProvisionedThroughputExceeded',
        );
    });
});

// ── Status and index maintenance ──────────────────────────────────────

describe('status writes', () => {
    it('takes a terminal job out of the sweep index in the same write', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: {} });

        await markSucceeded(TENANT_ID, JOB_ID);

        const call = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        expect(call.UpdateExpression).toMatch(/REMOVE .*#sweepPk, #sweepSk/);
        expect(call.ExpressionAttributeNames?.['#sweepPk']).toBe('SWEEP_PK');
        expect(call.ExpressionAttributeValues).not.toHaveProperty(':gsi1pk');
    });

    it('stores the failure where the read routes already look for it', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: {} });

        await markFailed(TENANT_ID, JOB_ID, { code: 'WORKER_FAILED', message: 'out of memory' });

        const call = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        // Under `result.error`, so a caller polling statusUrl gets the reason
        // without a second lookup.
        expect(call.ExpressionAttributeValues?.[':result']).toEqual({
            error: { code: 'WORKER_FAILED', message: 'out of memory' },
        });
    });

    it('carries a result reference when the payload was offloaded', async () => {
        ddbMock.on(UpdateCommand).resolves({ Attributes: {} });

        await markSucceeded(TENANT_ID, JOB_ID, {
            result: null,
            resultRef: { bucket: 'b', key: 'k', sizeBytes: 900_000, contentType: 'application/json' },
        });

        const call = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
        expect(call.ExpressionAttributeValues?.[':resultRef']).toMatchObject({ key: 'k' });
    });
});

// ── Conditional create ────────────────────────────────────────────────

describe('createJob idempotency', () => {
    const job = {
        tenantId: TENANT_ID,
        jobId: JOB_ID,
        userId: 'user-1',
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

    it('writes unconditionally by default', async () => {
        ddbMock.on(PutCommand).resolves({});

        await createJob(job);

        const call = ddbMock.commandCalls(PutCommand)[0].args[0].input;
        expect(call.ConditionExpression).toBeUndefined();
    });

    it('refuses to overwrite when the id came from an idempotency key', async () => {
        // Conditional rather than read-then-write: two simultaneous submissions of
        // the same logical request race on the same key, and exactly one may win.
        ddbMock.on(PutCommand).rejects(conditionalFailure());

        await expect(createJob(job, { failIfExists: true })).rejects.toBeInstanceOf(
            JobAlreadyExistsError,
        );
    });

    it('accepts an invoke job, which the old closed union could not express', async () => {
        ddbMock.on(PutCommand).resolves({});

        await createJob({ ...job, invocationType: 'audio_transcription' });

        const call = ddbMock.commandCalls(PutCommand)[0].args[0].input;
        expect(call.Item?.invocationType).toBe('audio_transcription');
    });

    it('persists the deadline and idempotency key', async () => {
        ddbMock.on(PutCommand).resolves({});

        await createJob({
            ...job,
            deadlineAt: '2025-01-15T10:45:00Z',
            idempotencyKey: 'exec-1:node-1:0',
        });

        const call = ddbMock.commandCalls(PutCommand)[0].args[0].input;
        expect(call.Item?.deadlineAt).toBe('2025-01-15T10:45:00Z');
        expect(call.Item?.idempotencyKey).toBe('exec-1:node-1:0');
    });
});

// ── Error surface ─────────────────────────────────────────────────────

describe('JobTransitionError', () => {
    it('names the job and reads differently for each reason', () => {
        expect(new JobTransitionError('j-1', 'already_terminal').message).toContain('terminal');
        expect(new JobTransitionError('j-1', 'missing').message).toContain('does not exist');
    });
});
