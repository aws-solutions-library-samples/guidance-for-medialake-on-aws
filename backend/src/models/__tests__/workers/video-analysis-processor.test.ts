/**
 * Unit tests for the queued TwelveLabs Pegasus processor.
 *
 * The processor owns no Pegasus logic of its own: it runs the shared invocation
 * pipeline with a `providerTask`, and turns the pipeline's pending signal into a
 * re-drive. These tests pin that contract, the idempotency key, and the bound.
 *
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import type { ProviderInvocationHandle } from '../../infra/invocation-repository.js';

const executeInvocation = vi.hoisted(() => vi.fn());

vi.mock('../../application/execute-invocation.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../application/execute-invocation.js')>()),
    executeInvocation,
}));

const { ProviderTaskPendingSignal } = await import('../../application/execute-invocation.js');
const { processVideoAnalysis } = await import(
    '../../workers/async-job-worker/processors/video-analysis.js'
);
const { PROCESSORS } = await import('../../workers/async-job-worker/processors/index.js');
const { VIDEO_ANALYSIS_MAX_POLL_ATTEMPTS, VIDEO_ANALYSIS_REQUEUE_DELAY_SECONDS } = await import(
    '../../domain/job-deadlines.js'
);

function payload(): HydratedJobPayload {
    return {
        jobId: 'job-7',
        tenantId: 't-1',
        userId: 'u-1',
        logicalModelId: 'pegasus',
        provider: 'twelvelabs',
        providerModelId: 'pegasus1.5',
        region: 'us-east-1',
        invocationType: 'video_analysis',
        requestPayload: {
            request: { model: 'twelvelabs/pegasus1.5', mode: 'video-analyze', input: {} },
            caller: { sourceService: 'pipeline-node' },
        },
    } as unknown as HydratedJobPayload;
}

const handle: ProviderInvocationHandle = {
    itemIndex: 0,
    itemId: 'video',
    invocationArn: 'task-1',
    outputS3Uri: 'twelvelabs-analyze:segments',
    status: 'InProgress',
};

beforeEach(() => {
    executeInvocation.mockReset();
});

describe('processVideoAnalysis', () => {
    it('runs the shared pipeline with the job id as idempotency key and restored caller', async () => {
        executeInvocation.mockImplementation(async () => {
            throw new ProviderTaskPendingSignal([handle]);
        });
        await processVideoAnalysis(payload(), [], 0);

        const args = executeInvocation.mock.calls[0][0];
        expect(args.mode).toBe('async');
        expect(args.invocationId).toBe('job-7');
        expect(args.caller).toEqual({ sourceService: 'pipeline-node' });
        expect(args.providerTask).toEqual({ handles: [], idempotencyKey: 'job-7' });
    });

    it('times the invocation from when the job was queued, not from the last pickup', async () => {
        executeInvocation.mockImplementation(async () => {
            throw new ProviderTaskPendingSignal([handle]);
        });
        const queuedAt = new Date(Date.now() - 6 * 60_000).toISOString();
        await processVideoAnalysis(payload(), [handle], 12, queuedAt);
        expect(executeInvocation.mock.calls[0][0].startTime).toBe(Date.parse(queuedAt));
    });

    it('falls back to now when the queue time is missing or unparseable', async () => {
        executeInvocation.mockImplementation(async () => {
            throw new ProviderTaskPendingSignal([handle]);
        });
        const before = Date.now();
        await processVideoAnalysis(payload(), [], 0, 'not-a-date');
        expect(executeInvocation.mock.calls[0][0].startTime).toBeGreaterThanOrEqual(before);
    });

    it('turns the pending signal into a re-drive carrying the task handle', async () => {
        executeInvocation.mockImplementation(async () => {
            throw new ProviderTaskPendingSignal([handle]);
        });
        const outcome = await processVideoAnalysis(payload(), [], 0);
        expect(outcome).toEqual({
            outcome: 'pending',
            providerInvocations: [handle],
            requeueDelaySeconds: VIDEO_ANALYSIS_REQUEUE_DELAY_SECONDS,
        });
    });

    it('returns the pipeline result and marks the handle completed', async () => {
        const success = {
            invocationId: 'job-7',
            invocationType: 'video_analysis',
            response: { output: { text: '', segments: [] } },
            usage: { outputTokens: 5 },
            cost: { totalCost: null, currency: 'USD' },
            latencyMs: 10,
        };
        executeInvocation.mockResolvedValue(success);
        const outcome = await processVideoAnalysis(payload(), [handle], 3);
        expect(outcome.outcome).toBe('done');
        if (outcome.outcome === 'done') {
            expect(outcome.success).toBe(success);
            expect(outcome.providerInvocations[0].status).toBe('Completed');
        }
    });

    it('fails with a named timeout at the poll ceiling instead of polling forever', async () => {
        executeInvocation.mockImplementation(async () => {
            throw new ProviderTaskPendingSignal([handle]);
        });
        await expect(
            processVideoAnalysis(payload(), [handle], VIDEO_ANALYSIS_MAX_POLL_ATTEMPTS),
        ).rejects.toMatchObject({ code: 'PEGASUS_TASK_TIMEOUT' });
        // One last read, never a new task: a task that finished since the previous
        // pickup still completes.
        expect(executeInvocation).toHaveBeenCalledTimes(1);
        expect(executeInvocation.mock.calls[0][0].providerTask.handles).toEqual([handle]);
    });

    it('at the ceiling, a task that finished since the last pickup completes', async () => {
        executeInvocation.mockResolvedValue({ invocationId: 'job-7', response: {} });
        const outcome = await processVideoAnalysis(payload(), [handle], VIDEO_ANALYSIS_MAX_POLL_ATTEMPTS);
        expect(outcome.outcome).toBe('done');
    });

    it('on Bedrock, the ceiling is the small refusal bound and makes no call', async () => {
        const { BEDROCK_PEGASUS_MAX_ATTEMPTS } = await import('../../domain/job-deadlines.js');
        await expect(
            processVideoAnalysis({ ...payload(), provider: 'bedrock' } as never, [], BEDROCK_PEGASUS_MAX_ATTEMPTS),
        ).rejects.toMatchObject({ code: 'PEGASUS_RATE_LIMITED' });
        expect(executeInvocation).not.toHaveBeenCalled();
    });

    it('lets a genuine failure propagate', async () => {
        executeInvocation.mockImplementation(async () => {
            throw new Error('boom');
        });
        await expect(processVideoAnalysis(payload(), [handle], 1)).rejects.toThrow('boom');
    });
});

describe('processVideoAnalysis — backpressure', () => {
    it('re-drives on a retryable Pegasus error, keeping the task handle', async () => {
        const { PegasusError } = await import('../../infra/pegasus-adapter.js');
        executeInvocation.mockImplementation(async () => {
            throw new PegasusError('TwelveLabs analyze task status returned 429', 503, true);
        });
        const outcome = await processVideoAnalysis(payload(), [handle], 2);
        expect(outcome).toEqual({
            outcome: 'pending',
            providerInvocations: [handle],
            requeueDelaySeconds: VIDEO_ANALYSIS_REQUEUE_DELAY_SECONDS,
        });
    });

    it("waits for TwelveLabs' Retry-After instead of re-driving early", async () => {
        const { PegasusError } = await import('../../infra/pegasus-adapter.js');
        executeInvocation.mockImplementation(async () => {
            throw new PegasusError('TwelveLabs analyze returned 429', 503, true, 'PEGASUS_ERROR', 120);
        });
        const outcome = await processVideoAnalysis(payload(), [handle], 2);
        expect(outcome).toMatchObject({ outcome: 'pending', requeueDelaySeconds: 120 });

        executeInvocation.mockImplementation(async () => {
            throw new PegasusError('TwelveLabs analyze returned 429', 503, true, 'PEGASUS_ERROR', 7200);
        });
        const capped = await processVideoAnalysis(payload(), [handle], 2);
        expect(capped).toMatchObject({ outcome: 'pending', requeueDelaySeconds: 900 });
    });

    it('bounds a submit that is refused forever, even before a task exists', async () => {
        await expect(
            processVideoAnalysis(payload(), [], VIDEO_ANALYSIS_MAX_POLL_ATTEMPTS),
        ).rejects.toMatchObject({ code: 'PEGASUS_TASK_TIMEOUT' });
    });

    it('fails on a non-retryable Pegasus error', async () => {
        const { PegasusError } = await import('../../infra/pegasus-adapter.js');
        executeInvocation.mockImplementation(async () => {
            throw new PegasusError('bad request', 422, false);
        });
        await expect(processVideoAnalysis(payload(), [handle], 2)).rejects.toThrow('bad request');
    });
});

describe('processor registry', () => {
    it('registers video_analysis, and reports the event as already published', async () => {
        executeInvocation.mockResolvedValue({
            response: { output: {} },
            usage: {},
            cost: { totalCost: null, currency: 'USD' },
            latencyMs: 1,
        });
        const processor = PROCESSORS.video_analysis!;
        const result = await processor.run(payload(), {
            remainingMs: 60_000,
            providerInvocations: [handle],
            pollAttempts: 1,
        });
        // The pipeline wrote the record and published ModelInvoked; the runner
        // must not publish a second one or the spend is counted twice.
        expect(result).toMatchObject({ outcome: 'done', invokedEventPublished: true });
    });
});

describe('processVideoAnalysis — Amazon Bedrock (one call)', () => {
    const bedrock = () => ({ ...payload(), provider: 'bedrock' }) as unknown as HydratedJobPayload;

    it('finishes in the first pickup with no task handle, passing the Lambda deadline down', async () => {
        const success = { invocationId: 'job-7', response: { output: { text: 'ok' } } };
        executeInvocation.mockResolvedValue(success);
        const outcome = await processVideoAnalysis(bedrock(), [], 0, null, 600_000);
        expect(outcome).toEqual({ outcome: 'done', success, providerInvocations: [] });
        expect(executeInvocation).toHaveBeenCalledOnce();
        const args = executeInvocation.mock.calls[0][0];
        expect(args.providerTask.handles).toEqual([]);
        expect(args.deadlineAt).toBeGreaterThan(Date.now());
        expect(args.deadlineAt).toBeLessThanOrEqual(Date.now() + 600_000);
    });

    it('re-drives a refusal that ran nothing, without a handle', async () => {
        const { PegasusError } = await import('../../infra/pegasus-adapter.js');
        executeInvocation.mockRejectedValue(new PegasusError('Bedrock throttled', 429, true, 'PEGASUS_ERROR'));
        const outcome = await processVideoAnalysis(bedrock(), [], 3);
        expect(outcome).toEqual({
            outcome: 'pending',
            providerInvocations: [],
            requeueDelaySeconds: VIDEO_ANALYSIS_REQUEUE_DELAY_SECONDS,
        });
    });
});
