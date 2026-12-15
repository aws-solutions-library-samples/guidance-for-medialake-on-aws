/**
 * Tests for the job lifecycle runner.
 *
 * The first describe block is the important one. SQS is at-least-once and the
 * queue's visibility timeout is deliberately longer than the Lambda budget, so a
 * redelivery after completion is an expected event — and re-running the job would
 * invoke the provider again and bill again. For a fifteen-minute model that is real
 * money for zero new information.
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';

const mockGetJob = vi.fn();
const mockInvocationRecordExists = vi.fn();
const mockMarkProcessing = vi.fn();
const mockWriteInvocationRecord = vi.fn();
const mockMarkSucceeded = vi.fn();
const mockMarkFailed = vi.fn();
const mockRequeueJob = vi.fn();
const mockPublishEvent = vi.fn();
const mockRunInvoke = vi.fn();
const mockRunEmbed = vi.fn();
const mockBumpPollGeneration = vi.fn();
const mockAddMetric = vi.fn();

class JobTransitionError extends Error {
    constructor(
        readonly jobId: string,
        readonly reason: 'already_terminal' | 'missing' | 'leased' | 'superseded',
        readonly leaseUntil?: string,
    ) {
        super(reason);
        this.name = 'JobTransitionError';
    }
}

vi.mock('../../infra/invocation-repository.js', () => ({
    getJob: (...a: unknown[]) => mockGetJob(...a),
    invocationRecordExists: (...a: unknown[]) => mockInvocationRecordExists(...a),
    markProcessing: (...a: unknown[]) => mockMarkProcessing(...a),
    markSucceeded: (...a: unknown[]) => mockMarkSucceeded(...a),
    writeInvocationRecord: (...a: unknown[]) => mockWriteInvocationRecord(...a),
    markFailed: (...a: unknown[]) => mockMarkFailed(...a),
    bumpPollGeneration: (...a: unknown[]) => mockBumpPollGeneration(...a),
    JobTransitionError,
}));

const mockRecordOutcome = vi.fn();
vi.mock('../../workers/async-job-worker/deployment-outcome.js', () => ({
    recordDeploymentOutcome: (...a: unknown[]) => mockRecordOutcome(...a),
}));

vi.mock('../../workers/async-job-worker/worker-metrics.js', () => ({
    workerMetrics: { addMetric: (...a: unknown[]) => mockAddMetric(...a) },
}));

vi.mock('../../infra/sqs-client.js', () => ({
    requeueJob: (...a: unknown[]) => mockRequeueJob(...a),
}));

vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: (...a: unknown[]) => mockPublishEvent(...a),
}));

vi.mock('../../workers/async-job-worker/processors/index.js', () => ({
    PROCESSORS: {
        chat: { run: (...a: unknown[]) => mockRunInvoke(...a) },
        embedding: { run: (...a: unknown[]) => mockRunEmbed(...a) },
        image_generation: { run: (...a: unknown[]) => mockRunInvoke(...a) },
        audio_generation: { run: (...a: unknown[]) => mockRunInvoke(...a) },
    },
}));

vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        warn = vi.fn();
        error = vi.fn();
        info = vi.fn();
    },
}));

const { runJob, JobRequeueFailedError, leaseDeferralSeconds } = await import(
    '../../workers/async-job-worker/run-job.js'
);
const { deadlineMsFor } = await import('../../domain/job-deadlines.js');

const payload = {
    jobId: 'job-1',
    tenantId: 't-1',
    userId: 'u-1',
    logicalModelId: 'm-1',
    aliasId: null,
    routeIndex: null,
    provider: 'bedrock',
    providerModelId: 'pm',
    region: 'us-east-1',
    invocationType: 'chat' as const,
};

const REMAINING_MS = 10 * 60 * 1000;

/** Detail types published, in order. */
function publishedTypes(): string[] {
    return mockPublishEvent.mock.calls.map(
        (c) => (c[0] as { detailType: string }).detailType,
    );
}

beforeEach(() => {
    vi.clearAllMocks();
    mockInvocationRecordExists.mockResolvedValue(false);
    mockGetJob.mockResolvedValue({
        jobId: 'job-1',
        status: 'queued',
        requestPayload: { request: { model: 'm' } },
        providerInvocations: [],
        pollAttempts: 0,
        pollGeneration: 0,
    });
    mockMarkProcessing.mockResolvedValue({ pollGeneration: 0 });
    mockBumpPollGeneration.mockResolvedValue(true);
    mockRequeueJob.mockResolvedValue('msg-1');
    mockMarkSucceeded.mockResolvedValue({});
    mockMarkFailed.mockResolvedValue({});
    mockPublishEvent.mockResolvedValue(undefined);
    mockRunInvoke.mockResolvedValue({
        outcome: 'done',
        result: { output: { messages: [] } },
        usage: { inputTokens: 10, outputTokens: 5 },
        cost: { totalCost: 0.01, currency: 'USD' },
        latencyMs: 1000,
        invokedEventPublished: true,
    });
});

// ── The worker's own budget ──────────────────────────────────────────

describe('a provider call that would outlive the worker', () => {
    it('is abandoned and fails the job as MODEL_TIMEOUT instead of orphaning it', async () => {
        // 60 s left is all headroom, so the budget aborts at once. The processor waits
        // on its call exactly as a slow model would, then rejects the way the AI SDK
        // and the Lambda client do when their signal aborts.
        mockRunInvoke.mockImplementation(
            (_p: unknown, ctx: { abortSignal: AbortSignal }) =>
                new Promise((_resolve, reject) => {
                    ctx.abortSignal.addEventListener('abort', () =>
                        reject(Object.assign(new Error('This operation was aborted'), { name: 'AbortError' })),
                    );
                }),
        );

        await runJob(payload, 60_000);

        // Before this, Lambda killed the worker mid-call: nothing was written, the job
        // stayed `processing`, and the sweeper failed it 20 minutes later as "worker lost".
        expect(mockMarkFailed).toHaveBeenCalledWith(
            't-1',
            'job-1',
            expect.objectContaining({ code: 'MODEL_TIMEOUT' }),
        );
        expect(publishedTypes()).toContain('ModelInvocationFailed');
    });

    it('hands every processor a live budget signal', async () => {
        await runJob(payload, REMAINING_MS);
        const ctx = mockRunInvoke.mock.calls[0][1] as { abortSignal: AbortSignal };
        expect(ctx.abortSignal).toBeInstanceOf(AbortSignal);
        expect(ctx.abortSignal.aborted).toBe(false);
    });
});

// ── The run deadline starts at pickup ─────────────────────────────────

describe('the deadline written with the lease', () => {
    it('counts the run bound from pickup, not from submission', async () => {
        // A burst-queued chat job: submitted long ago, its stored deadline already
        // close. Queue time is not a lost worker, so the lease write moves it out.
        mockGetJob.mockResolvedValue({
            jobId: 'job-1',
            status: 'queued',
            requestPayload: { request: { model: 'm' } },
            deadlineAt: new Date(Date.now() - 60_000).toISOString(),
            pollGeneration: 0,
        });
        const before = Date.now();
        await runJob(payload, REMAINING_MS);
        const after = Date.now();

        const lease = mockMarkProcessing.mock.calls[0][2] as { deadlineAt: string; lease: unknown };
        expect(lease.lease).toEqual({ acquireUntil: expect.any(String) });
        const deadline = Date.parse(lease.deadlineAt);
        const bound = deadlineMsFor('chat', 'bedrock');
        expect(deadline).toBeGreaterThanOrEqual(before + bound);
        expect(deadline).toBeLessThanOrEqual(after + bound);
    });

    it('never moves a later stored deadline earlier', async () => {
        const later = new Date(Date.now() + 10 * 60 * 60 * 1000).toISOString();
        mockGetJob.mockResolvedValue({
            jobId: 'job-1',
            status: 'queued',
            requestPayload: { request: { model: 'm' } },
            deadlineAt: later,
            pollGeneration: 0,
        });
        await runJob(payload, REMAINING_MS);

        const lease = mockMarkProcessing.mock.calls[0][2] as { deadlineAt: string };
        expect(lease.deadlineAt).toBe(later);
    });
});

// ── The at-least-once guard ───────────────────────────────────────────

describe('duplicate delivery', () => {
    it('does not re-run a job that already succeeded', async () => {
        mockGetJob.mockResolvedValue({ jobId: 'job-1', status: 'succeeded', requestPayload: {} });

        await runJob(payload, REMAINING_MS);

        // The whole point: no provider call, no second charge.
        expect(mockRunInvoke).not.toHaveBeenCalled();
        expect(mockMarkProcessing).not.toHaveBeenCalled();
        expect(mockMarkSucceeded).not.toHaveBeenCalled();
    });

    it('does not re-run a job that already failed', async () => {
        mockGetJob.mockResolvedValue({ jobId: 'job-1', status: 'failed', requestPayload: {} });

        await runJob(payload, REMAINING_MS);

        expect(mockRunInvoke).not.toHaveBeenCalled();
    });

    it('does not publish a second terminal event for a finished job', async () => {
        // A duplicate ModelJobCompleted would resume a pipeline execution twice.
        mockGetJob.mockResolvedValue({ jobId: 'job-1', status: 'succeeded', requestPayload: {} });

        await runJob(payload, REMAINING_MS);

        expect(mockPublishEvent).not.toHaveBeenCalled();
    });

    it('stops when it loses the race to another delivery', async () => {
        // Both deliveries saw `queued`; this one lost the conditional write.
        mockMarkProcessing.mockRejectedValue(new JobTransitionError('job-1', 'already_terminal'));

        await runJob(payload, REMAINING_MS);

        expect(mockRunInvoke).not.toHaveBeenCalled();
    });

    it('drops the delivery when another worker holds the job lease', async () => {
        mockGetJob.mockResolvedValue({ status: 'processing', requestPayload: {} });
        mockMarkProcessing.mockRejectedValueOnce(new JobTransitionError('job-1', 'leased'));
        await runJob(payload, 60_000);
        expect(mockRunInvoke).not.toHaveBeenCalled();
        expect(mockMarkFailed).not.toHaveBeenCalled();
        expect(mockRequeueJob).not.toHaveBeenCalled();
    });

    it('defers, not drops, a leased message that carries a generation', async () => {
        // Current-generation message refused only by the lease: it may be the only
        // valid message left, so it is re-sent unchanged until the lease runs out.
        mockGetJob.mockResolvedValue({ status: 'processing', requestPayload: {}, pollGeneration: 2 });
        const leaseUntil = new Date(Date.now() + 120_000).toISOString();
        mockMarkProcessing.mockRejectedValueOnce(
            new JobTransitionError('job-1', 'leased', leaseUntil),
        );
        const current = { ...payload, pollGeneration: 2 };

        await runJob(current, 60_000);

        expect(mockRequeueJob).toHaveBeenCalledTimes(1);
        const [sent, delay] = mockRequeueJob.mock.calls[0];
        expect(sent).toEqual(current);
        expect(delay).toBeGreaterThan(0);
        expect(delay).toBeGreaterThanOrEqual(120);
        expect(delay).toBeLessThanOrEqual(900);
        expect(mockBumpPollGeneration).not.toHaveBeenCalled();
        expect(mockRunInvoke).not.toHaveBeenCalled();
        expect(mockMarkFailed).not.toHaveBeenCalled();
        expect(publishedTypes()).toEqual([]);
        expect(mockAddMetric).toHaveBeenCalledWith('LeasedMessagesDeferred', expect.anything(), 1);
    });

    it('still drops a leased message with no generation (initial enqueue)', async () => {
        mockGetJob.mockResolvedValue({ status: 'processing', requestPayload: {} });
        mockMarkProcessing.mockRejectedValueOnce(
            new JobTransitionError('job-1', 'leased', new Date(Date.now() + 60_000).toISOString()),
        );
        await runJob(payload, 60_000);
        expect(mockRequeueJob).not.toHaveBeenCalled();
        expect(mockBumpPollGeneration).not.toHaveBeenCalled();
    });

    it('lets a failed deferral send propagate so SQS redelivers the current message', async () => {
        mockGetJob.mockResolvedValue({ status: 'processing', requestPayload: {} });
        mockMarkProcessing.mockRejectedValueOnce(new JobTransitionError('job-1', 'leased'));
        mockRequeueJob.mockRejectedValueOnce(new Error('sqs down'));
        await expect(runJob({ ...payload, pollGeneration: 1 }, 60_000)).rejects.toThrow('sqs down');
    });

    it('computes the deferral delay from the lease expiry, clamped to 1..900 s', () => {
        const now = Date.parse('2026-01-01T00:00:00Z');
        expect(leaseDeferralSeconds('2026-01-01T00:02:00Z', now)).toBe(125);
        expect(leaseDeferralSeconds('2025-12-31T23:00:00Z', now)).toBe(1);
        expect(leaseDeferralSeconds('2026-01-01T01:00:00Z', now)).toBe(900);
        expect(leaseDeferralSeconds(undefined, now)).toBe(60);
        expect(leaseDeferralSeconds('not-a-date', now)).toBe(60);
    });

    it('checks the poll generation in the same write that takes the lease', async () => {
        await runJob({ ...payload, pollGeneration: 3 }, 60_000);
        const pickup = mockMarkProcessing.mock.calls[0][2];
        expect(pickup.payloadGeneration).toBe(3);
        expect(pickup.lease.acquireUntil).toBeDefined();
    });

    it('accepts an initial-enqueue message with no generation', async () => {
        await runJob(payload, 60_000);
        expect(mockMarkProcessing.mock.calls[0][2].payloadGeneration).toBeUndefined();
        expect(mockRunInvoke).toHaveBeenCalled();
    });

    it('accepts a fast wake that arrives before its bump lands', async () => {
        // The record is still at 1; the message carries 2. `record <= payload` holds.
        mockGetJob.mockResolvedValue({
            jobId: 'job-1',
            status: 'processing',
            requestPayload: { request: { model: 'm' } },
            pollGeneration: 1,
        });
        await runJob({ ...payload, invocationType: 'image_generation', pollGeneration: 2 }, 60_000);
        expect(mockRunInvoke).toHaveBeenCalled();
    });

    it('drops a superseded message silently: no provider call, no failure, no announcement', async () => {
        mockGetJob.mockResolvedValue({ status: 'processing', requestPayload: {}, pollGeneration: 4 });
        mockMarkProcessing.mockRejectedValueOnce(new JobTransitionError('job-1', 'superseded'));

        await expect(runJob({ ...payload, pollGeneration: 2 }, 60_000)).resolves.toBeUndefined();

        expect(mockRunInvoke).not.toHaveBeenCalled();
        expect(mockInvocationRecordExists).not.toHaveBeenCalled();
        expect(mockMarkFailed).not.toHaveBeenCalled();
        expect(mockRequeueJob).not.toHaveBeenCalled();
        expect(mockPublishEvent).not.toHaveBeenCalled();
        expect(mockAddMetric).toHaveBeenCalledWith('SupersededMessagesDropped', 'Count', 1);
    });

    it('takes the lease at pickup for the remaining budget', async () => {
        mockGetJob.mockResolvedValue({ status: 'queued', requestPayload: {} });
        mockRunInvoke.mockResolvedValue({ outcome: 'done', result: {}, usage: {} });
        const before = Date.now();
        await runJob(payload, 60_000);
        const pickup = mockMarkProcessing.mock.calls[0][2];
        const until = Date.parse(pickup.lease.acquireUntil);
        expect(until).toBeGreaterThanOrEqual(before + 60_000);
        expect(until).toBeLessThan(before + 60_000 + 5_000);
    });

    it('drops a message whose job record is gone', async () => {
        // Nothing to run, no status to move, nobody to answer. Failing the batch
        // would redeliver forever.
        mockGetJob.mockResolvedValue(null);

        await runJob(payload, REMAINING_MS);

        expect(mockRunInvoke).not.toHaveBeenCalled();
        expect(mockMarkFailed).not.toHaveBeenCalled();
    });
});

// ── Success ───────────────────────────────────────────────────────────

describe('successful job', () => {
    it('marks processing then succeeded', async () => {
        await runJob(payload, REMAINING_MS);

        expect(mockMarkProcessing).toHaveBeenCalledWith(
            't-1',
            'job-1',
            expect.objectContaining({ startedAt: expect.any(String) }),
        );
        expect(mockMarkSucceeded).toHaveBeenCalledWith(
            't-1',
            'job-1',
            expect.objectContaining({ result: { output: { messages: [] } } }),
        );
        expect(mockRecordOutcome).toHaveBeenCalledWith('t-1', 'job-1', 'succeeded');
    });

    it('persists usage on the job, not only on the ModelInvoked event', async () => {
        // For an UNPRICED model the measured quantities are the only observable
        // record of what the job consumed. An internal SageMaker model reports
        // PRICING_UNAVAILABLE by design, so a caller polling statusUrl for an audio
        // separation saw a null cost and nothing else — no way to tell a 20-second
        // job from a 20-minute one. The event stream carried it; the job read API,
        // which is what a caller actually polls, did not.
        await runJob(payload, REMAINING_MS);

        const opts = mockMarkSucceeded.mock.calls[0]?.[2] as Record<string, unknown>;
        expect(opts).toHaveProperty('usage');
        expect(opts.usage).not.toBeUndefined();
    });

    it('counts the pickup so poll bounds and computeSeconds are not stuck at zero', async () => {
        // Nothing wrote pollAttempts, so `stored.pollAttempts` never advanced. Two
        // things depended on it silently: a processor's poll bound is compared against
        // it (so the bound could never be reached, and a stuck job re-queued until the
        // sweeper's wall-clock deadline caught it instead), and the audio processor
        // derives computeSeconds from it — so a six-minute separation reported
        // `computeSeconds: 0`, the only cost signal an unpriced model has.
        mockGetJob.mockResolvedValue({
            jobId: 'job-1',
            status: 'processing',
            requestPayload: { request: { model: 'm' } },
            providerInvocations: [],
            pollAttempts: 3,
        });
        mockRunInvoke.mockResolvedValue({
            outcome: 'pending',
            providerInvocations: [],
            requeueDelaySeconds: 60,
        });

        await runJob(payload, REMAINING_MS);

        expect(mockMarkProcessing).toHaveBeenLastCalledWith(
            't-1',
            'job-1',
            expect.objectContaining({ pollAttempts: 4 }),
        );
    });

    it('starts the count at one when the record has never been polled', async () => {
        mockGetJob.mockResolvedValue({
            jobId: 'job-1',
            status: 'processing',
            requestPayload: { request: { model: 'm' } },
            providerInvocations: [],
        });
        mockRunInvoke.mockResolvedValue({
            outcome: 'pending',
            providerInvocations: [],
            requeueDelaySeconds: 60,
        });

        await runJob(payload, REMAINING_MS);

        expect(mockMarkProcessing).toHaveBeenLastCalledWith(
            't-1',
            'job-1',
            expect.objectContaining({ pollAttempts: 1 }),
        );
    });

    it('publishes the control event so a paused pipeline resumes', async () => {
        await runJob(payload, REMAINING_MS);

        expect(publishedTypes()).toContain('ModelJobCompleted');
        const event = mockPublishEvent.mock.calls
            .map((c) => c[0] as Record<string, unknown>)
            .find((e) => e.detailType === 'ModelJobCompleted')!;
        // snake_case: the router's correlation paths read detail.job_id.
        expect(event.job_id).toBe('job-1');
        expect(event.tenant_id).toBe('t-1');
        expect(event.status).toBe('completed');
        expect(event.statusUrl).toBe('/v1/models/jobs/job-1');
    });

    it('never puts the result in the event', async () => {
        // EventBridge caps a detail at 256 KB and a model response can exceed it, so
        // an event carrying the answer would fail on exactly the large jobs whose
        // completion matters most.
        mockRunInvoke.mockResolvedValue({
            outcome: 'done',
            result: { output: { secret: 'x'.repeat(5000) } },
            invokedEventPublished: true,
        });

        await runJob(payload, REMAINING_MS);

        const serialized = JSON.stringify(mockPublishEvent.mock.calls);
        expect(serialized).not.toContain('x'.repeat(5000));
    });

    it('does not publish a second ModelInvoked when the pipeline already did', async () => {
        // executeInvocation publishes it with the real usage and cost; publishing
        // again here would double-count the spend in the cost aggregator.
        await runJob(payload, REMAINING_MS);

        expect(publishedTypes().filter((t) => t === 'ModelInvoked')).toHaveLength(0);
    });

    it('publishes ModelInvoked for a job type that does not publish its own', async () => {
        mockRunInvoke.mockResolvedValue({
            outcome: 'done',
            result: {},
            cost: { totalCost: 0.5, currency: 'USD' },
            invokedEventPublished: false,
        });

        await runJob(payload, REMAINING_MS);

        expect(publishedTypes()).toContain('ModelInvoked');
    });

    it('carries the submission-time caller on the ModelInvoked it publishes itself', async () => {
        // The Pipelines model-cost ledger attributes by callerContext.executionId;
        // without this every asynchronous job read as unattributed spend.
        mockRunInvoke.mockResolvedValue({
            outcome: 'done',
            result: {},
            cost: { totalCost: 0.5, currency: 'USD' },
            invokedEventPublished: false,
        });

        await runJob(
            {
                ...payload,
                sourceService: 'pipeline-node',
                callerContext: { pipelineId: 'p-1', executionId: 'e-1', nodeRunId: 'r-1' },
            },
            REMAINING_MS,
        );

        const invoked = mockPublishEvent.mock.calls
            .map((c) => c[0] as Record<string, unknown>)
            .find((e) => e.detailType === 'ModelInvoked');
        expect(invoked).toMatchObject({
            sourceService: 'pipeline-node',
            callerContext: { pipelineId: 'p-1', executionId: 'e-1', nodeRunId: 'r-1' },
        });
    });
});

// ── Failure ───────────────────────────────────────────────────────────

describe('failed job', () => {
    it('records the classified failure and announces both facts', async () => {
        mockRunInvoke.mockRejectedValue(
            Object.assign(new Error("Model 'x' has been removed"), {
                name: 'ModelRemovedError',
                code: 'MODEL_REMOVED',
            }),
        );

        await runJob(payload, REMAINING_MS);

        expect(mockMarkFailed).toHaveBeenCalledWith(
            't-1',
            'job-1',
            expect.objectContaining({ code: 'MODEL_REMOVED' }),
        );
        expect(mockRecordOutcome).toHaveBeenCalledWith('t-1', 'job-1', 'failed');
        const types = publishedTypes();
        // The billing fact AND the control fact. Without the latter a paused
        // pipeline waits out its whole task timeout on a job already known to have
        // failed.
        expect(types).toContain('ModelInvocationFailed');
        expect(types).toContain('ModelJobCompleted');
    });

    it('carries the error code and message on the control event', async () => {
        mockRunInvoke.mockRejectedValue(
            Object.assign(new Error('provider exploded'), { name: 'PegasusError', statusCode: 502 }),
        );

        await runJob(payload, REMAINING_MS);

        const event = mockPublishEvent.mock.calls
            .map((c) => c[0] as Record<string, unknown>)
            .find((e) => e.detailType === 'ModelJobCompleted')!;
        expect(event.status).toBe('failed');
        expect(event.error).toEqual({
            code: 'PEGASUS_ERROR',
            message: 'provider exploded',
        });
    });

    it('does not overwrite a terminal state recorded by another delivery', async () => {
        mockRunInvoke.mockRejectedValue(new Error('boom'));
        mockMarkFailed.mockRejectedValue(new JobTransitionError('job-1', 'already_terminal'));

        await runJob(payload, REMAINING_MS);

        // Returned early rather than announcing a failure over someone else's
        // recorded outcome.
        expect(publishedTypes()).not.toContain('ModelJobCompleted');
    });

    it('fails a job whose type has no processor rather than leaving it queued', async () => {
        await runJob({ ...payload, invocationType: 'video_analysis' }, REMAINING_MS);

        expect(mockMarkFailed).toHaveBeenCalledWith(
            't-1',
            'job-1',
            expect.objectContaining({ code: 'UNSUPPORTED_JOB_TYPE' }),
        );
        expect(publishedTypes()).toContain('ModelJobCompleted');
    });
});

// ── A paid success whose result could not be stored ───────────────────

describe('result persistence failure', () => {
    it('does NOT report a successful paid invocation as failed', async () => {
        // The provider ran, answered and billed. Only our write failed. Recording a
        // failure would tell the caller something untrue about work they paid for and
        // would resume a paused pipeline down its error branch for a call that worked.
        mockMarkSucceeded.mockRejectedValue(new Error('dynamo down'));

        await expect(runJob(payload, REMAINING_MS)).rejects.toMatchObject({
            name: 'JobResultPersistFailedError',
        });

        expect(mockMarkFailed).not.toHaveBeenCalled();
        // Nothing announced: a failure event here would be a lie, and a success event
        // would point at a result that was never stored.
        expect(publishedTypes()).not.toContain('ModelJobCompleted');
    });

    it('retries the terminal write before giving up', async () => {
        // A transient blip must not discard an answer that has already been paid for.
        mockMarkSucceeded
            .mockRejectedValueOnce(new Error('throttled'))
            .mockResolvedValueOnce({});

        await runJob(payload, REMAINING_MS);

        expect(mockMarkSucceeded).toHaveBeenCalledTimes(2);
        expect(publishedTypes()).toContain('ModelJobCompleted');
    });

    /** A record a previous attempt already started: the only case the guard looks up. */
    const redelivered = {
        jobId: 'job-1',
        status: 'processing',
        requestPayload: { request: { model: 'm' } },
        providerInvocations: [],
        pollAttempts: 0,
        timing: {
            queuedAt: '2026-11-04T03:00:00.000Z',
            startedAt: '2026-11-04T03:00:01.000Z',
            completedAt: null,
        },
    };

    it('does not re-invoke the provider when the redelivered job already ran', async () => {
        // The guard against double-billing on the redelivery the above rethrow causes:
        // an invocation record already exists, so the model call is known to have
        // happened and must not happen again.
        mockGetJob.mockResolvedValue(redelivered);
        mockInvocationRecordExists.mockResolvedValue(true);

        await runJob(payload, REMAINING_MS);

        expect(mockRunInvoke).not.toHaveBeenCalled();
    });

    it('skips the lookup on the first delivery of a queued job', async () => {
        // No attempt has started, so no record can exist; the query would only cost.
        mockGetJob.mockResolvedValue({
            ...redelivered,
            status: 'queued',
            timing: { queuedAt: '2026-11-04T03:00:00.000Z', startedAt: null, completedAt: null },
        });
        mockInvocationRecordExists.mockResolvedValue(true);

        await runJob(payload, REMAINING_MS);

        expect(mockInvocationRecordExists).not.toHaveBeenCalled();
        expect(mockRunInvoke).toHaveBeenCalledTimes(1);
    });

    it('checks a redelivery for an existing invocation only after taking the lease', async () => {
        // Checked before the lease, two concurrent deliveries could both see "no
        // record" and both call the provider.
        mockGetJob.mockResolvedValue(redelivered);

        await runJob(payload, REMAINING_MS);

        const leaseOrder = mockMarkProcessing.mock.invocationCallOrder[0];
        const lookupOrder = mockInvocationRecordExists.mock.invocationCallOrder[0];
        expect(leaseOrder).toBeLessThan(lookupOrder);
        // Bounded to records written since the job was queued.
        expect(mockInvocationRecordExists).toHaveBeenCalledWith('t-1', 'job-1', {
            since: '2026-11-04T03:00:00.000Z',
            // Only a call that answered was paid for; a throttled attempt left `error`.
            successOnly: true,
        });
        expect(mockRunInvoke).toHaveBeenCalledTimes(1);
    });

    it('checks a queued job that carries a previous start time', async () => {
        // `startedAt` is the evidence, whatever the status says.
        mockGetJob.mockResolvedValue({ ...redelivered, status: 'queued' });

        await runJob(payload, REMAINING_MS);

        expect(mockInvocationRecordExists).toHaveBeenCalledTimes(1);
    });

    it('does not look up or invoke when another worker holds the lease', async () => {
        mockGetJob.mockResolvedValue(redelivered);
        mockMarkProcessing.mockRejectedValueOnce(new JobTransitionError('job-1', 'leased'));

        await runJob(payload, REMAINING_MS);

        expect(mockInvocationRecordExists).not.toHaveBeenCalled();
        expect(mockRunInvoke).not.toHaveBeenCalled();
    });

    it('lets an incomplete lookup fail the delivery and releases the lease', async () => {
        mockGetJob.mockResolvedValue(redelivered);
        mockInvocationRecordExists.mockRejectedValueOnce(new Error('lookup incomplete'));

        await expect(runJob(payload, REMAINING_MS)).rejects.toThrow(/lookup incomplete/);
        expect(mockRunInvoke).not.toHaveBeenCalled();
        expect(mockMarkFailed).not.toHaveBeenCalled();
        // Taken, then given back so the redelivery is not dropped as `leased`.
        expect(mockMarkProcessing).toHaveBeenCalledTimes(2);
        expect(mockMarkProcessing.mock.calls[1]).toEqual(['t-1', 'job-1', { lease: 'release' }]);
    });

    it('still fails the delivery with the lookup error when the release also fails', async () => {
        mockGetJob.mockResolvedValue(redelivered);
        mockInvocationRecordExists.mockRejectedValueOnce(new Error('lookup incomplete'));
        mockMarkProcessing
            .mockResolvedValueOnce({})
            .mockRejectedValueOnce(new Error('dynamo down'));

        await expect(runJob(payload, REMAINING_MS)).rejects.toThrow(/lookup incomplete/);
        expect(mockRunInvoke).not.toHaveBeenCalled();
    });

    it('closes such a job with a reason that says it was charged once', async () => {
        mockGetJob.mockResolvedValue(redelivered);
        mockInvocationRecordExists.mockResolvedValue(true);

        await runJob(payload, REMAINING_MS);

        expect(mockMarkFailed).toHaveBeenCalledWith(
            't-1',
            'job-1',
            expect.objectContaining({ code: 'RESULT_PERSIST_FAILED' }),
        );
        const msg = (mockMarkFailed.mock.calls[0][2] as { message: string }).message;
        expect(msg).toMatch(/charged once/i);
        // And whatever was waiting is told, rather than timing out.
        expect(publishedTypes()).toContain('ModelJobCompleted');
    });
});

// ── Still running ─────────────────────────────────────────────────────

describe('pending job', () => {
    const embedPayload = { ...payload, invocationType: 'embedding' as const };

    beforeEach(() => {
        mockRunEmbed.mockResolvedValue({
            outcome: 'pending',
            providerInvocations: [{ itemIndex: 0, invocationArn: 'arn:x' }],
            requeueDelaySeconds: 30,
        });
    });

    it('re-queues without reaching a terminal state', async () => {
        await runJob(embedPayload, REMAINING_MS);

        // One generation above the record (0).
        expect(mockRequeueJob).toHaveBeenCalledWith({ ...embedPayload, pollGeneration: 1 }, 30);
        expect(mockMarkSucceeded).not.toHaveBeenCalled();
        expect(mockMarkFailed).not.toHaveBeenCalled();
        // Not terminal, so nothing is announced — a pipeline must keep waiting.
        expect(mockPublishEvent).not.toHaveBeenCalled();
    });

    it('releases the worker lease when it parks', async () => {
        await runJob(embedPayload, REMAINING_MS);
        const park = mockMarkProcessing.mock.calls.at(-1)?.[2];
        expect(park.lease).toBe('release');
    });

    it('persists the provider handles before re-queueing', async () => {
        // A crash between the two strands running provider work with no pointer
        // to it, so the next pickup would start a second one and double the bill.
        await runJob(embedPayload, REMAINING_MS);

        expect(mockMarkProcessing).toHaveBeenCalledWith(
            't-1',
            'job-1',
            expect.objectContaining({
                providerInvocations: [{ itemIndex: 0, invocationArn: 'arn:x' }],
            }),
        );
    });

    it('pushes the sweeper deadline out past the next pickup', async () => {
        // The heartbeat. The submission-time deadline assumes pickups a minute
        // apart, but a pickup holds the message for the worker's whole budget, so
        // a healthy hour-long embed was closed as "worker lost" three pickups in.
        // Being picked up again is the proof of life; the deadline follows it.
        const before = Date.now();
        await runJob(embedPayload, REMAINING_MS);

        // The park write (the last one); the lease write carries the pickup deadline.
        const call = mockMarkProcessing.mock.calls.at(-1);
        expect(call).toBeDefined();
        expect((call![2] as { lease?: unknown }).lease).toBe('release');
        const deadline = Date.parse((call![2] as { deadlineAt: string }).deadlineAt);
        // Must cover the Lambda ceiling (15 min) + the 30 s re-drive + slack.
        expect(deadline - before).toBeGreaterThan(15 * 60 * 1000 + 30 * 1000);
        // And not be a whole-loop deadline: the ceiling bounds total runtime.
        expect(deadline - before).toBeLessThan(60 * 60 * 1000);
    });

    it('re-drives one generation above the parked record, then bumps it', async () => {
        // The park write returns the record as it now is: a wake that bumped the
        // generation while this worker held the lease is accounted for.
        mockMarkProcessing.mockResolvedValueOnce({ pollGeneration: 0 }).mockResolvedValueOnce({ pollGeneration: 4 });

        await runJob({ ...embedPayload, pollGeneration: 2 }, REMAINING_MS);

        expect(mockRequeueJob).toHaveBeenCalledWith(
            { ...embedPayload, pollGeneration: 5 },
            30,
        );
        expect(mockBumpPollGeneration).toHaveBeenCalledWith('t-1', 'job-1', 5);
        expect(mockRequeueJob.mock.invocationCallOrder[0]).toBeLessThan(
            mockBumpPollGeneration.mock.invocationCallOrder[0],
        );
    });

    it('leaves the job healthy when the bump fails after the send', async () => {
        // The record stays at its old generation, so the new message and any older
        // one both remain acceptable: a lost bump cannot strand the job.
        mockBumpPollGeneration.mockRejectedValue(new Error('throttled'));

        await expect(runJob(embedPayload, REMAINING_MS)).resolves.toBeUndefined();
        expect(mockRequeueJob).toHaveBeenCalledTimes(1);
        expect(mockMarkFailed).not.toHaveBeenCalled();
    });

    it('rethrows a re-queue failure instead of failing a healthy job', async () => {
        // The provider work is running and already billing. Marking the job failed
        // would discard it; letting the message return to the queue resumes it.
        mockRequeueJob.mockRejectedValue(new Error('sqs down'));

        await expect(runJob(embedPayload, REMAINING_MS)).rejects.toBeInstanceOf(
            JobRequeueFailedError,
        );
        expect(mockMarkFailed).not.toHaveBeenCalled();
    });
});

/**
 * The invocation LEDGER for async jobs.
 *
 * A generation job published ModelInvoked — so the cost aggregator saw it and
 * monthly spend was right — but never wrote an Invocation row, and the usage views
 * read that table. A \$0.21 video therefore appeared in "Monthly Spend" while
 * "Spend by model" and "Recent invocations" omitted it, leaving the largest line of
 * spend with no model attribution anywhere in the UI.
 */
describe('invocation ledger for generation jobs', () => {
    it('writes a ledger row carrying the model, usage and cost', async () => {
        mockRunInvoke.mockResolvedValue({
            outcome: 'done',
            result: { imageCount: 1 },
            usage: { images: 1, megapixels: 0.262144 },
            cost: { totalCost: 0.000786432, currency: 'USD' },
            latencyMs: 1234,
            invokedEventPublished: false,
        });

        await runJob({ ...payload, invocationType: 'image_generation' }, REMAINING_MS);

        expect(mockWriteInvocationRecord).toHaveBeenCalledTimes(1);
        const rec = mockWriteInvocationRecord.mock.calls[0][0] as Record<string, unknown>;
        expect(rec).toMatchObject({
            tenantId: 't-1',
            invocationId: 'job-1',
            provider: 'bedrock',
            providerModelId: 'pm',
            invocationType: 'image_generation',
            mode: 'async',
            status: 'success',
            usage: { images: 1, megapixels: 0.262144 },
            cost: { totalCost: 0.000786432, currency: 'USD' },
        });
    });

    it('does NOT write a second row when the pipeline already recorded one', async () => {
        // Default mockRunInvoke reports invokedEventPublished: true.
        await runJob(payload, REMAINING_MS);
        expect(mockWriteInvocationRecord).not.toHaveBeenCalled();
    });

    it('does not fail a billable job when the ledger write fails', async () => {
        mockWriteInvocationRecord.mockRejectedValueOnce(new Error('throttled'));
        mockRunInvoke.mockResolvedValue({
            outcome: 'done',
            result: {},
            usage: { audioSeconds: 5 },
            cost: { totalCost: 0.001, currency: 'USD' },
            latencyMs: 20,
            invokedEventPublished: false,
        });

        // The provider already ran and billed. A ledger failure must not report the
        // work as failed — the aggregate is still correct from the event.
        await expect(
            runJob({ ...payload, invocationType: 'audio_generation' }, REMAINING_MS),
        ).resolves.toBeUndefined();
        expect(mockMarkSucceeded).toHaveBeenCalled();
    });
});

// ── Lease + generation lifecycle: a job is never left with no valid message ──

describe('leased wake with a dying holder', () => {
    /**
     * An in-memory job record and queue. `markProcessing` applies the same
     * classification order as `transitionJob`: terminal, then superseded, then
     * leased. The invariant checked after every step: the queue holds at least one
     * message the record would accept (generation absent or >= the record's).
     */
    it('keeps one valid message when the lease holder dies after a wake', async () => {
        const record = {
            jobId: 'job-1',
            status: 'processing' as string,
            requestPayload: { request: { model: 'm' } },
            providerInvocations: [],
            pollAttempts: 0,
            pollGeneration: 1,
            leaseUntil: null as string | null,
        };
        const queue: Array<{ pollGeneration?: number }> = [];

        const acceptable = () =>
            queue.some(
                (m) => m.pollGeneration === undefined || m.pollGeneration >= record.pollGeneration,
            );

        mockGetJob.mockImplementation(async () => ({ ...record }));
        mockMarkProcessing.mockImplementation(
            async (_t: string, _j: string, opts: { payloadGeneration?: number; lease?: { acquireUntil: string } }) => {
                if (record.status === 'succeeded' || record.status === 'failed') {
                    throw new JobTransitionError('job-1', 'already_terminal');
                }
                if (opts.payloadGeneration !== undefined && record.pollGeneration > opts.payloadGeneration) {
                    throw new JobTransitionError('job-1', 'superseded');
                }
                if (record.leaseUntil && Date.parse(record.leaseUntil) > Date.now()) {
                    throw new JobTransitionError('job-1', 'leased', record.leaseUntil);
                }
                record.leaseUntil = opts.lease?.acquireUntil ?? null;
                return { ...record };
            },
        );
        mockRequeueJob.mockImplementation(async (msg: { pollGeneration?: number }) => {
            queue.push(msg);
            return 'msg';
        });
        mockMarkSucceeded.mockImplementation(async () => {
            record.status = 'succeeded';
            return { ...record };
        });

        // 1. Worker A holds the lease on backstop gen 1 (its message is in flight).
        const backstop = { ...payload, pollGeneration: 1 };
        queue.push(backstop);
        record.leaseUntil = new Date(Date.now() + 120_000).toISOString();

        // 2. Provider callback: the wake sends gen 2, then bumps the record.
        queue.push({ ...payload, pollGeneration: 2 });
        record.pollGeneration = 2;
        expect(acceptable()).toBe(true);

        // 3. Worker B picks up gen 2: refused as leased -> deferred, not dropped.
        const wake = queue.pop()!;
        await runJob(wake as typeof backstop, 60_000);
        expect(mockRunInvoke).not.toHaveBeenCalled();
        expect(queue.at(-1)).toEqual(wake);
        expect(acceptable()).toBe(true);

        // 4. A dies without re-driving; SQS redelivers its gen-1 message.
        await runJob(backstop, 60_000);
        queue.splice(queue.indexOf(backstop), 1);
        expect(mockRunInvoke).not.toHaveBeenCalled();
        expect(acceptable()).toBe(true);

        // 5. A's lease expires; the deferred gen-2 copy runs the job.
        record.leaseUntil = new Date(Date.now() - 1000).toISOString();
        const deferred = queue.pop()!;
        await runJob(deferred as typeof backstop, 60_000);
        expect(mockRunInvoke).toHaveBeenCalledTimes(1);
        expect(record.status).toBe('succeeded');
    });
});

// ── A Deployment that is still being set up ──────────────────────────

describe('a job sent while its Deployment is provisioning', () => {
    const imagePayload = { ...payload, invocationType: 'image_generation' as const };

    async function unavailable(blockingStatus: string, retryable = true) {
        const { ModelUnavailableError } = await import('../../domain/model-unavailable.js');
        return new ModelUnavailableError('no eligible Deployment', { blockingStatus }, { retryable });
    }

    function stored(queuedAgoMs: number) {
        mockGetJob.mockResolvedValue({
            jobId: 'job-1',
            status: 'queued',
            requestPayload: { request: { model: 'm' } },
            providerInvocations: [],
            pollAttempts: 2,
            pollGeneration: 0,
            timing: { queuedAt: new Date(Date.now() - queuedAgoMs).toISOString() },
        });
    }

    it('waits and is re-driven with a backoff instead of failing', async () => {
        stored(60_000);
        mockRunInvoke.mockRejectedValue(await unavailable('provisioning'));

        await runJob(imagePayload, REMAINING_MS);

        expect(mockMarkFailed).not.toHaveBeenCalled();
        expect(mockMarkProcessing).toHaveBeenLastCalledWith(
            't-1',
            'job-1',
            expect.objectContaining({ pollAttempts: 3, lease: 'release' }),
        );
        expect(mockRequeueJob).toHaveBeenCalledWith(
            expect.objectContaining({ pollGeneration: 1 }),
            60, // 15 s doubled twice
        );
    });

    it('fails once the wait since submission has run out', async () => {
        stored(2 * 60 * 60 * 1000);
        mockRunInvoke.mockRejectedValue(await unavailable('provisioning'));

        await runJob(imagePayload, REMAINING_MS);

        expect(mockRequeueJob).not.toHaveBeenCalled();
        expect(mockMarkFailed).toHaveBeenCalledWith(
            't-1',
            'job-1',
            expect.objectContaining({ code: 'MODEL_UNAVAILABLE' }),
        );
    });

    it('still fails at once for a state that does not clear by itself', async () => {
        stored(60_000);
        mockRunInvoke.mockRejectedValue(await unavailable('failed'));

        await runJob(imagePayload, REMAINING_MS);

        expect(mockRequeueJob).not.toHaveBeenCalled();
        expect(mockMarkFailed).toHaveBeenCalled();
    });
});
