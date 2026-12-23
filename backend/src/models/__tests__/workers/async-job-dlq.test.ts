/**
 * Tests for the async job DLQ consumer.
 *
 * A job becomes terminal only because the worker made it so. When the worker cannot
 * — out of memory, killed at its timeout — nothing is written, the message exhausts
 * maxReceiveCount, and it arrives here. Before this existed the job stayed
 * `processing` for its 90-day TTL and any pipeline waiting on it waited out its own
 * task timeout to learn nothing.
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { SQSEvent } from 'aws-lambda';

const mockGetJob = vi.fn();
const mockMarkFailed = vi.fn();
const mockPublishEvent = vi.fn();

class JobTransitionError extends Error {
    constructor(
        readonly jobId: string,
        readonly reason: 'already_terminal' | 'missing' | 'leased',
    ) {
        super(reason);
        this.name = 'JobTransitionError';
    }
}

vi.mock('../../infra/invocation-repository.js', () => ({
    getJob: (...a: unknown[]) => mockGetJob(...a),
    markFailed: (...a: unknown[]) => mockMarkFailed(...a),
    JobTransitionError,
}));

vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: (...a: unknown[]) => mockPublishEvent(...a),
}));

vi.mock('@medialake/utilities', () => ({
    backgroundMiddleware: () => ({ before: () => undefined }),
}));

vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        warn = vi.fn();
        error = vi.fn();
        info = vi.fn();
    },
}));

vi.mock('@aws-lambda-powertools/tracer', () => ({ Tracer: class {} }));
vi.mock('@aws-lambda-powertools/metrics', () => ({
    Metrics: class {
        addMetric = vi.fn();
    },
    MetricUnit: { Count: 'Count' },
}));

const { handler: middyHandler } = await import('../../workers/async-job-dlq/index.js');
// The middy-wrapped handler takes `{ signal }` as its third argument, not a callback.
const handler = (
    event: Parameters<typeof middyHandler>[0],
    context: Parameters<typeof middyHandler>[1],
    _callback?: unknown,
) => middyHandler(event, context, { signal: new AbortController().signal });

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
    invocationType: 'chat',
};

function makeEvent(body: unknown): SQSEvent {
    return {
        Records: [
            {
                messageId: 'msg-1',
                body: typeof body === 'string' ? body : JSON.stringify(body),
            } as never,
        ],
    };
}

function publishedTypes(): string[] {
    return mockPublishEvent.mock.calls.map((c) => (c[0] as { detailType: string }).detailType);
}

beforeEach(() => {
    vi.clearAllMocks();
    mockGetJob.mockResolvedValue({ jobId: 'job-1', status: 'processing' });
    mockMarkFailed.mockResolvedValue({});
    mockPublishEvent.mockResolvedValue(undefined);
});

describe('async job DLQ consumer', () => {
    it('records a terminal failure for a job whose worker never finished', async () => {
        await handler(makeEvent(payload), {} as never, () => undefined);

        expect(mockMarkFailed).toHaveBeenCalledWith(
            't-1',
            'job-1',
            expect.objectContaining({ code: 'WORKER_FAILED' }),
            { onlyIfLeaseExpired: true },
        );
    });

    it('publishes both terminal events so a paused pipeline resumes', async () => {
        await handler(makeEvent(payload), {} as never, () => undefined);

        const types = publishedTypes();
        expect(types).toContain('ModelInvocationFailed');
        expect(types).toContain('ModelJobCompleted');
    });

    it('reports the failure as actionable on the control event', async () => {
        await handler(makeEvent(payload), {} as never, () => undefined);

        const event = mockPublishEvent.mock.calls
            .map((c) => c[0] as Record<string, unknown>)
            .find((e) => e.detailType === 'ModelJobCompleted')!;
        expect(event.status).toBe('failed');
        expect((event.error as { code: string }).code).toBe('WORKER_FAILED');
        // Says what to do about it rather than only that it broke.
        expect((event.error as { message: string }).message).toMatch(/[Rr]esubmit/);
    });

    it('leaves a job that actually succeeded alone', async () => {
        // The message may have been dead-lettered for an unrelated reason. Reporting
        // a succeeded job as failed would be worse than doing nothing.
        mockGetJob.mockResolvedValue({ jobId: 'job-1', status: 'succeeded' });

        await handler(makeEvent(payload), {} as never, () => undefined);

        expect(mockMarkFailed).not.toHaveBeenCalled();
        expect(mockPublishEvent).not.toHaveBeenCalled();
    });

    it('leaves an already-failed job alone', async () => {
        mockGetJob.mockResolvedValue({ jobId: 'job-1', status: 'failed' });

        await handler(makeEvent(payload), {} as never, () => undefined);

        expect(mockMarkFailed).not.toHaveBeenCalled();
    });

    it('does nothing for a job with no record', async () => {
        mockGetJob.mockResolvedValue(null);

        await handler(makeEvent(payload), {} as never, () => undefined);

        expect(mockMarkFailed).not.toHaveBeenCalled();
    });

    it('drops an unparseable message instead of cycling it forever', async () => {
        // It cannot be correlated to a job, so there is nothing to do for it and
        // rethrowing would only bring it back here.
        await expect(
            handler(makeEvent('not json at all'), {} as never, () => undefined),
        ).resolves.not.toThrow();

        expect(mockMarkFailed).not.toHaveBeenCalled();
    });

    it('returns the message as a batch item failure when the failure cannot be recorded', async () => {
        // The record is the durable answer. If it cannot be written the message must
        // stay for another attempt rather than be consumed silently.
        mockMarkFailed.mockRejectedValue(new Error('dynamo down'));

        await expect(handler(makeEvent(payload), {} as never, () => undefined)).resolves.toEqual({
            batchItemFailures: [{ itemIdentifier: 'msg-1' }],
        });
    });

    it('retries only the failed record of a batch', async () => {
        // Failing the whole batch redelivered records already finalised, which
        // re-announced their terminal events.
        const event: SQSEvent = {
            Records: ['msg-a', 'msg-b', 'msg-c'].map((messageId, i) => ({
                messageId,
                body: JSON.stringify({ ...payload, jobId: `job-${i}` }),
            })) as never,
        };
        mockMarkFailed.mockImplementation(async (_t: string, jobId: string) => {
            if (jobId === 'job-1') throw new Error('throttled');
            return {};
        });

        const result = await handler(event, {} as never, () => undefined);

        expect(result).toEqual({ batchItemFailures: [{ itemIdentifier: 'msg-b' }] });
        expect(mockMarkFailed).toHaveBeenCalledTimes(3);
        // Terminal events only for the two records that were finalised.
        expect(publishedTypes().filter((t) => t === 'ModelJobCompleted')).toHaveLength(2);
    });

    it('retries a record whose job could not be read instead of dropping it', async () => {
        mockGetJob.mockRejectedValue(new Error('ProvisionedThroughputExceededException'));

        await expect(handler(makeEvent(payload), {} as never, () => undefined)).resolves.toEqual({
            batchItemFailures: [{ itemIdentifier: 'msg-1' }],
        });
        expect(mockMarkFailed).not.toHaveBeenCalled();
    });

    it('reports no failures for a fully processed batch', async () => {
        await expect(handler(makeEvent(payload), {} as never, () => undefined)).resolves.toEqual({
            batchItemFailures: [],
        });
    });

    it('stops quietly when another writer got there first', async () => {
        mockMarkFailed.mockRejectedValue(new JobTransitionError('job-1', 'already_terminal'));

        await expect(
            handler(makeEvent(payload), {} as never, () => undefined),
        ).resolves.not.toThrow();
        expect(mockPublishEvent).not.toHaveBeenCalled();
    });
    it('treats a job deleted between the read and the write as done', async () => {
        mockMarkFailed.mockRejectedValue(new JobTransitionError('job-1', 'missing'));

        await expect(handler(makeEvent(payload), {} as never, () => undefined)).resolves.toEqual({
            batchItemFailures: [],
        });
        expect(mockPublishEvent).not.toHaveBeenCalled();
    });

    it('reports already_terminal as done, not as a batch failure', async () => {
        mockMarkFailed.mockRejectedValue(new JobTransitionError('job-1', 'already_terminal'));

        await expect(handler(makeEvent(payload), {} as never, () => undefined)).resolves.toEqual({
            batchItemFailures: [],
        });
    });

    it('retries, without failing or announcing, a job a live worker still leases', async () => {
        // The dead-lettered message may be one of two in flight for a job another
        // worker is running; failing it would discard a result already being billed.
        mockMarkFailed.mockRejectedValue(new JobTransitionError('job-1', 'leased'));

        await expect(handler(makeEvent(payload), {} as never, () => undefined)).resolves.toEqual({
            batchItemFailures: [{ itemIdentifier: 'msg-1' }],
        });
        expect(mockPublishEvent).not.toHaveBeenCalled();
    });
});
