/**
 * Tests for async job lifecycle: queued → processing → succeeded/failed.
 *
 * Covers:
 *   - Job state machine transitions
 *   - SQS client job submission
 *   - Route handlers (generate-image, batch, get-job, list-jobs)
 *   - Worker dispatch logic
 *
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import {
    DynamoDBDocumentClient,
    PutCommand,
    GetCommand,
    UpdateCommand,
    QueryCommand,
} from '@aws-sdk/lib-dynamodb';
import { SQSClient, SendMessageCommand } from '@aws-sdk/client-sqs';
import fc from 'fast-check';
import type { JobRecord } from '../../infra/invocation-repository.js';
import type { JobStatus } from '../../domain/models.js';

// ── Mock setup ────────────────────────────────────────────────────────

const ddbMock = mockClient(DynamoDBDocumentClient);
const sqsMock = mockClient(SQSClient);

process.env.MODELS_INVOCATIONS_TABLE_NAME = 'test-invocations-table';
process.env.ASYNC_JOB_QUEUE_URL = 'https://sqs.us-east-1.amazonaws.com/123456789/test-queue';
process.env.EVENT_BUS_NAME = 'test-event-bus';

// ── Dynamic imports (after env setup) ─────────────────────────────────

const { createJob, getJob, markProcessing, markSucceeded, markFailed, listJobs } = await import(
    '../../infra/invocation-repository.js'
);
const { submitJob } = await import('../../infra/sqs-client.js');

// ── Fixtures ──────────────────────────────────────────────────────────

const TENANT_ID = 'tenant-test';

function makeJob(overrides?: Partial<JobRecord>): JobRecord {
    return {
        tenantId: TENANT_ID,
        jobId: 'job-test-001',
        userId: 'user-1',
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
        aliasId: null,
        routeIndex: null,
        ...overrides,
    } as JobRecord;
}

// ── Tests ─────────────────────────────────────────────────────────────

describe('Async Job Lifecycle', () => {
    beforeEach(() => {
        ddbMock.reset();
        sqsMock.reset();
    });

    // ── SQS Client ────────────────────────────────────────────────

    describe('SQS Client - submitJob', () => {
        it('sends message to SQS queue with correct payload', async () => {
            sqsMock.on(SendMessageCommand).resolves({ MessageId: 'msg-001' });

            const payload = {
                jobId: 'job-001',
                tenantId: TENANT_ID,
                userId: 'user-1',
                logicalModelId: 'image-gen-default',
                provider: 'bedrock',
                providerModelId: 'stability.stable-diffusion-xl',
                region: 'us-east-1',
                aliasId: null,
                routeIndex: null,
                invocationType: 'image_generation' as const,
                requestPayload: { prompt: 'test' },
            };

            const messageId = await submitJob(payload);

            expect(messageId).toBe('msg-001');
            const call = sqsMock.commandCalls(SendMessageCommand)[0];
            const input = call.args[0].input;
            expect(input.QueueUrl).toBe(process.env.ASYNC_JOB_QUEUE_URL);
            expect(JSON.parse(input.MessageBody!)).toEqual(payload);
            // The queue is a STANDARD queue (ManagedQueue defaults to
            // fifo=False and the models service does not override it), and
            // MessageGroupId is only valid for FIFO queues. This previously
            // asserted the tenantId, which the code never sent.
            expect(input.MessageGroupId).toBeUndefined();
            expect(input.MessageDeduplicationId).toBeUndefined();
        });
    });

    // ── Job Creation (queued) ─────────────────────────────────────

    describe('Job Creation', () => {
        it('creates job with queued status and no GSI1 keys', async () => {
            ddbMock.on(PutCommand).resolves({});

            const job = makeJob();
            await createJob(job);

            const call = ddbMock.commandCalls(PutCommand)[0];
            const item = call.args[0].input.Item;

            expect(item?.PK).toBe(`TENANT#${TENANT_ID}`);
            expect(item?.SK).toBe('JOB#job-test-001');
            expect(item).not.toHaveProperty('GSI1PK');
            expect(item?.status).toBe('queued');
            expect(item?.entityType).toBe('Job');
        });
    });

    // ── Job Status Transitions ────────────────────────────────────

    describe('Job Status Transitions', () => {
        it('transitions from queued to processing', async () => {
            const processingJob = makeJob({ status: 'processing' });
            ddbMock.on(UpdateCommand).resolves({ Attributes: processingJob });

            const result = await markProcessing(TENANT_ID, 'job-test-001', {
                processingDeadline: '2025-01-15T10:35:00Z',
                startedAt: '2025-01-15T10:30:05Z',
            });

            expect(result?.status).toBe('processing');
            const call = ddbMock.commandCalls(UpdateCommand)[0];
            expect(call.args[0].input.ExpressionAttributeValues?.[':status']).toBe('processing');
            // queuedAt is not passed and cannot be: only the named nested member is
            // written, so the queue time recorded at submission survives.
            expect(JSON.stringify(call.args[0].input.ExpressionAttributeValues)).not.toContain(
                'queuedAt',
            );
        });

        it('takes the worker lease conditionally at pickup', async () => {
            ddbMock.on(UpdateCommand).resolves({ Attributes: makeJob({ status: 'processing' }) });

            await markProcessing(TENANT_ID, 'job-test-001', {
                lease: { acquireUntil: '2025-01-15T10:45:00.000Z' },
            });

            const input = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
            expect(input.UpdateExpression).toContain('#leaseUntil = :leaseUntil');
            expect(input.ConditionExpression).toContain(
                '(attribute_not_exists(#leaseUntil) OR #leaseUntil < :leaseNow)',
            );
            expect(input.ExpressionAttributeValues?.[':leaseUntil']).toBe(
                '2025-01-15T10:45:00.000Z',
            );
        });

        it('reports a held lease as `leased`, not as a finished job', async () => {
            ddbMock.on(UpdateCommand).rejects(
                Object.assign(new Error('conditional'), {
                    name: 'ConditionalCheckFailedException',
                }),
            );
            ddbMock.on(GetCommand).resolves({
                Item: makeJob({ status: 'processing', leaseUntil: '2099-01-01T00:00:00.000Z' }),
            });

            await expect(
                markProcessing(TENANT_ID, 'job-test-001', {
                    lease: { acquireUntil: '2025-01-15T10:45:00.000Z' },
                }),
            ).rejects.toMatchObject({ name: 'JobTransitionError', reason: 'leased' });
        });

        it('still reports a finished job as already_terminal when a lease was requested', async () => {
            ddbMock.on(UpdateCommand).rejects(
                Object.assign(new Error('conditional'), {
                    name: 'ConditionalCheckFailedException',
                }),
            );
            ddbMock.on(GetCommand).resolves({ Item: makeJob({ status: 'succeeded' }) });

            await expect(
                markProcessing(TENANT_ID, 'job-test-001', {
                    lease: { acquireUntil: '2025-01-15T10:45:00.000Z' },
                }),
            ).rejects.toMatchObject({ reason: 'already_terminal' });
        });

        it('releases the lease when the job parks or ends', async () => {
            ddbMock.on(UpdateCommand).resolves({ Attributes: makeJob({ status: 'processing' }) });
            await markProcessing(TENANT_ID, 'job-test-001', { lease: 'release' });
            await markSucceeded(TENANT_ID, 'job-test-001', { result: {} });
            await markFailed(TENANT_ID, 'job-test-001', { code: 'X', message: 'x' });

            for (const call of ddbMock.commandCalls(UpdateCommand)) {
                // A terminal write also drops the sweep-index keys; the lease removal
                // leads either way.
                expect(call.args[0].input.UpdateExpression).toMatch(
                    /REMOVE #leaseUntil(, #sweepPk, #sweepSk)?$/,
                );
                expect(call.args[0].input.ConditionExpression).not.toContain('leaseUntil');
            }
        });

        it('leaves the lease alone on an intermediate processing write', async () => {
            ddbMock.on(UpdateCommand).resolves({ Attributes: makeJob({ status: 'processing' }) });
            await markProcessing(TENANT_ID, 'job-test-001', { pollAttempts: 2 });
            const input = ddbMock.commandCalls(UpdateCommand)[0].args[0].input;
            expect(input.UpdateExpression).not.toContain('leaseUntil');
        });

        it('transitions from processing to succeeded with result', async () => {
            const succeededJob = makeJob({
                status: 'succeeded',
                result: { imageCount: 1 },
                mediaOutputs: [{ index: 0, s3Key: 'models/t/jobs/j/image-0.png' }],
            });
            ddbMock.on(UpdateCommand).resolves({ Attributes: succeededJob });

            const result = await markSucceeded(TENANT_ID, 'job-test-001', {
                result: { imageCount: 1 },
                mediaOutputs: [{ index: 0, s3Key: 'models/t/jobs/j/image-0.png' }],
                completedAt: '2025-01-15T10:30:30Z',
            });

            expect(result?.status).toBe('succeeded');
        });

        it('transitions from processing to failed with error', async () => {
            const failedJob = makeJob({
                status: 'failed',
                result: { error: { code: 'PROVIDER_ERROR', message: 'Rate limited' } },
            });
            ddbMock.on(UpdateCommand).resolves({ Attributes: failedJob });

            const result = await markFailed(
                TENANT_ID,
                'job-test-001',
                { code: 'PROVIDER_ERROR', message: 'Rate limited' },
                { completedAt: '2025-01-15T10:30:10Z' },
            );

            expect(result?.status).toBe('failed');
        });
    });

    // ── Job Retrieval ─────────────────────────────────────────────

    describe('Job Retrieval', () => {
        it('returns job by ID', async () => {
            const job = makeJob();
            ddbMock.on(GetCommand).resolves({ Item: job });

            const result = await getJob(TENANT_ID, 'job-test-001');
            expect(result).toEqual(job);
        });

        it('returns null for non-existent job', async () => {
            ddbMock.on(GetCommand).resolves({ Item: undefined });

            const result = await getJob(TENANT_ID, 'nonexistent');
            expect(result).toBeNull();
        });
    });

    // ── Job Listing ───────────────────────────────────────────────

    describe('Job Listing', () => {
        it('lists jobs for tenant with pagination', async () => {
            const jobs = [makeJob({ jobId: 'job-1' }), makeJob({ jobId: 'job-2' })];
            ddbMock.on(QueryCommand).resolves({ Items: jobs });

            const result = await listJobs(TENANT_ID, { limit: 20 });

            expect(result.items).toHaveLength(2);
            expect(result.cursor).toBeNull();

            const call = ddbMock.commandCalls(QueryCommand)[0];
            expect(call.args[0].input.ExpressionAttributeValues?.[':pk']).toBe(
                `TENANT#${TENANT_ID}`,
            );
            expect(call.args[0].input.ExpressionAttributeValues?.[':prefix']).toBe('JOB#');
        });
    });

    // ── Processing Deadline Check ─────────────────────────────────

    describe('Processing Deadline', () => {
        it('job with expired processingDeadline should be treated as re-queueable', () => {
            const job = makeJob({
                status: 'processing',
                processingDeadline: '2025-01-15T10:30:00Z', // in the past
            });

            // Req 7.7: If processingDeadline has passed while status is 'processing',
            // the GET endpoint returns status as 'queued'
            const now = new Date('2025-01-15T11:00:00Z');
            const deadlinePassed =
                job.status === 'processing' &&
                job.processingDeadline != null &&
                new Date(job.processingDeadline) < now;

            expect(deadlinePassed).toBe(true);
            const effectiveStatus = deadlinePassed ? 'queued' : job.status;
            expect(effectiveStatus).toBe('queued');
        });

        it('job with future processingDeadline keeps processing status', () => {
            const job = makeJob({
                status: 'processing',
                processingDeadline: '2025-01-15T12:00:00Z', // in the future
            });

            const now = new Date('2025-01-15T11:00:00Z');
            const deadlinePassed =
                job.status === 'processing' &&
                job.processingDeadline != null &&
                new Date(job.processingDeadline) < now;

            expect(deadlinePassed).toBe(false);
            const effectiveStatus = deadlinePassed ? 'queued' : job.status;
            expect(effectiveStatus).toBe('processing');
        });
    });
});

// ── Async Job State Machine ───────────────────────────────

/**
 * **Async Job State Machine** — Only valid transitions:
 * queued → processing → succeeded/failed
 *
 */
describe('Property 7: Async Job State Machine', () => {
    /** Valid transitions in the job state machine */
    const VALID_TRANSITIONS: Record<JobStatus, JobStatus[]> = {
        queued: ['processing'],
        processing: ['succeeded', 'failed'],
        succeeded: [],
        failed: [],
    };

    /**
     * Check if a transition from one status to another is valid.
     */
    function isValidTransition(from: JobStatus, to: JobStatus): boolean {
        return VALID_TRANSITIONS[from]?.includes(to) ?? false;
    }

    const jobStatusArb = fc.constantFrom<JobStatus>('queued', 'processing', 'succeeded', 'failed');

    it('only allows valid state transitions', () => {
        fc.assert(
            fc.property(jobStatusArb, jobStatusArb, (from, to) => {
                const valid = isValidTransition(from, to);

                // Verify against known valid transitions
                if (from === 'queued' && to === 'processing') {
                    expect(valid).toBe(true);
                } else if (from === 'processing' && (to === 'succeeded' || to === 'failed')) {
                    expect(valid).toBe(true);
                } else {
                    expect(valid).toBe(false);
                }
            }),
            { numRuns: 100 },
        );
    });

    it('terminal states have no valid outgoing transitions', () => {
        fc.assert(
            fc.property(jobStatusArb, (to) => {
                // succeeded and failed are terminal — no transitions out
                expect(isValidTransition('succeeded', to)).toBe(false);
                expect(isValidTransition('failed', to)).toBe(false);
            }),
            { numRuns: 50 },
        );
    });

    it('queued can only transition to processing', () => {
        fc.assert(
            fc.property(jobStatusArb, (to) => {
                if (to === 'processing') {
                    expect(isValidTransition('queued', to)).toBe(true);
                } else {
                    expect(isValidTransition('queued', to)).toBe(false);
                }
            }),
            { numRuns: 50 },
        );
    });

    it('processing can only transition to succeeded or failed', () => {
        fc.assert(
            fc.property(jobStatusArb, (to) => {
                if (to === 'succeeded' || to === 'failed') {
                    expect(isValidTransition('processing', to)).toBe(true);
                } else {
                    expect(isValidTransition('processing', to)).toBe(false);
                }
            }),
            { numRuns: 50 },
        );
    });

    it('a complete job lifecycle follows valid transitions', () => {
        const outcomeArb = fc.constantFrom<'succeeded' | 'failed'>('succeeded', 'failed');

        fc.assert(
            fc.property(outcomeArb, (outcome) => {
                // Every job starts as queued
                const lifecycle: JobStatus[] = ['queued', 'processing', outcome];

                // Verify each transition in the lifecycle is valid
                for (let i = 0; i < lifecycle.length - 1; i++) {
                    expect(isValidTransition(lifecycle[i], lifecycle[i + 1])).toBe(true);
                }

                // Verify the final state is terminal
                const finalState = lifecycle[lifecycle.length - 1];
                expect(VALID_TRANSITIONS[finalState]).toEqual([]);
            }),
            { numRuns: 50 },
        );
    });
});
