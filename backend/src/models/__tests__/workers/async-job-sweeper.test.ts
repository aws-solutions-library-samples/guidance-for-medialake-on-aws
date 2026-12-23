/**
 * Tests for the stale-job sweeper's lease handling.
 *
 * The sweeper used to close any job past its submission deadline. A one-shot job
 * picked up late can run past that deadline while its worker is alive and holds
 * the lease; failing it released the lease mid-call, the provider still billed,
 * and the worker's success write then found a terminal job and discarded the answer.
 *
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockQueryDue = vi.fn();
const mockMarkFailed = vi.fn();
const mockPublishEvent = vi.fn();
const mockAddMetric = vi.fn();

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
    queryDueJobs: (...a: unknown[]) => mockQueryDue(...a),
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
        addMetric = (...a: unknown[]) => mockAddMetric(...a);
    },
    MetricUnit: { Count: 'Count' },
}));

const { handler: middyHandler, hasLiveLease } = await import(
    '../../workers/async-job-sweeper/index.js'
);
// The middy-wrapped handler takes `{ signal }` as its third argument, not a callback.
const handler = (
    event: Parameters<typeof middyHandler>[0],
    context: Parameters<typeof middyHandler>[1],
    _callback?: unknown,
) => middyHandler(event, context, { signal: new AbortController().signal });

const NOW = Date.parse('2026-11-04T04:00:00.000Z');
const PAST = '2026-11-04T03:30:00.000Z';
const FUTURE = '2026-11-04T04:10:00.000Z';

function job(jobId: string, extra: Record<string, unknown> = {}) {
    return {
        tenantId: 't-1',
        jobId,
        invocationType: 'chat',
        logicalModelId: 'm',
        provider: 'bedrock',
        providerModelId: 'pm',
        aliasId: null,
        routeIndex: null,
        status: 'processing',
        deadlineAt: PAST,
        ...extra,
    };
}

const run = () => handler({} as never, {} as never, () => undefined);

beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers();
    vi.setSystemTime(NOW);
    mockMarkFailed.mockResolvedValue({});
    mockPublishEvent.mockResolvedValue(undefined);
});

describe('stale job sweeper and the worker lease', () => {
    it('skips a past-deadline job whose lease has not expired', async () => {
        mockQueryDue.mockResolvedValue({ jobs: [job('leased', { leaseUntil: FUTURE })], leasedSkipped: 0 });

        await run();

        expect(mockMarkFailed).not.toHaveBeenCalled();
        expect(mockPublishEvent).not.toHaveBeenCalled();
    });

    it('fails a past-deadline job whose lease has expired, conditioned on the lease', async () => {
        mockQueryDue.mockResolvedValue({ jobs: [job('expired', { leaseUntil: PAST })], leasedSkipped: 0 });

        await run();

        expect(mockMarkFailed).toHaveBeenCalledWith(
            't-1',
            'expired',
            expect.objectContaining({ code: 'JOB_TIMEOUT' }),
            { onlyIfLeaseExpired: true },
        );
        expect(mockPublishEvent).toHaveBeenCalled();
    });

    it('fails a past-deadline job that never had a lease', async () => {
        mockQueryDue.mockResolvedValue({ jobs: [job('unleased')], leasedSkipped: 0 });

        await run();

        expect(mockMarkFailed).toHaveBeenCalledTimes(1);
    });

    it('announces nothing when a worker took the lease after the query', async () => {
        // The query is a snapshot; the conditional write is what decides.
        mockQueryDue.mockResolvedValue({ jobs: [job('raced')], leasedSkipped: 0 });
        mockMarkFailed.mockRejectedValue(new JobTransitionError('raced', 'leased'));

        await run();

        expect(mockPublishEvent).not.toHaveBeenCalled();
    });

    it('counts only closable jobs as stale', async () => {
        mockQueryDue.mockResolvedValue({ jobs: [
            job('leased', { leaseUntil: FUTURE }),
            job('expired', { leaseUntil: PAST }),
            job('live', { deadlineAt: FUTURE }),
        ], leasedSkipped: 0 });

        await run();

        expect(mockAddMetric).toHaveBeenCalledWith('StaleJobsFound', 'Count', 1);
        expect(mockMarkFailed).toHaveBeenCalledTimes(1);
    });

    it('asks the sparse index for jobs due before now, bounded per run', async () => {
        mockQueryDue.mockResolvedValue({ jobs: [], leasedSkipped: 0 });

        await run();

        expect(mockQueryDue).toHaveBeenCalledWith(new Date(NOW).toISOString(), { limit: 200 });
        expect(mockAddMetric).toHaveBeenCalledWith('StaleJobsFound', 'Count', 0);
    });

    it('closes every due job the query returns, oldest first', async () => {
        mockQueryDue.mockResolvedValue({
            jobs: [
                job('oldest', { deadlineAt: '2026-11-04T01:00:00.000Z' }),
                job('older', { deadlineAt: '2026-11-04T02:00:00.000Z' }),
            ],
            leasedSkipped: 3,
        });

        await run();

        expect(mockMarkFailed.mock.calls.map((c) => c[1])).toEqual(['oldest', 'older']);
        expect(mockAddMetric).toHaveBeenCalledWith('StaleJobsClosed', 'Count', 1);
    });

    it('reads an unparseable lease as not live', () => {
        expect(hasLiveLease(job('x', { leaseUntil: 'garbage' }) as never, NOW)).toBe(false);
        expect(hasLiveLease(job('x', { leaseUntil: null }) as never, NOW)).toBe(false);
        expect(hasLiveLease(job('x', { leaseUntil: FUTURE }) as never, NOW)).toBe(true);
    });
});
