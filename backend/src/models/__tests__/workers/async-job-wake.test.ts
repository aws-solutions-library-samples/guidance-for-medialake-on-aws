/**
 * The wake worker only re-queues a still-running job whose record carries a wake
 * payload for that same job; everything else is ignored.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getJob = vi.fn();
const requeueJob = vi.fn();
const bumpPollGeneration = vi.fn();
vi.mock('../../infra/invocation-repository.js', () => ({
    getJob: (...a: unknown[]) => getJob(...a),
    bumpPollGeneration: (...a: unknown[]) => bumpPollGeneration(...a),
}));
vi.mock('../../infra/sqs-client.js', () => ({
    requeueJob: (...a: unknown[]) => requeueJob(...a),
}));

const { wake } = await import('../../workers/async-job-wake/index.js');

const WAKE = {
    jobId: 'job-1',
    tenantId: 't-1',
    invocationType: 'video_generation',
};

function event(detail: Record<string, unknown> = {}) {
    return {
        source: 'media-lake.webhooks',
        'detail-type': 'WebhookReceived',
        detail: {
            tenant_id: 't-1',
            kind: 'callback',
            event_source: 'media-lake.models',
            job_id: 'job-1',
            delivery_id: 'dlv_1',
            ...detail,
        },
    };
}

function job(overrides: Record<string, unknown> = {}) {
    return {
        jobId: 'job-1',
        tenantId: 't-1',
        status: 'processing',
        pollGeneration: 0,
        providerInvocations: [{ itemId: 'fal-queue', status: 'InProgress', wake: WAKE }],
        ...overrides,
    };
}

beforeEach(() => {
    getJob.mockReset();
    requeueJob.mockReset();
    bumpPollGeneration.mockReset();
    requeueJob.mockResolvedValue('msg-1');
    bumpPollGeneration.mockResolvedValue(true);
});

describe('wake', () => {
    it('re-queues a running job immediately', async () => {
        getJob.mockResolvedValue(job());
        expect(await wake(event())).toBe('woken');
        expect(getJob).toHaveBeenCalledWith('t-1', 'job-1');
        // The record is at generation 0, so the wake is generation 1.
        expect(requeueJob).toHaveBeenCalledWith({ ...WAKE, pollGeneration: 1 }, 0);
        expect(bumpPollGeneration).toHaveBeenCalledWith('t-1', 'job-1', 1);
    });

    it('supersedes the older delayed backstop by sending one generation above the record', async () => {
        // The worker parked with a backstop at generation 3; the wake goes out at 4
        // and raises the record to 4, so the backstop is dropped when it arrives.
        getJob.mockResolvedValue(job({ pollGeneration: 3 }));
        expect(await wake(event())).toBe('woken');
        expect(requeueJob).toHaveBeenCalledWith({ ...WAKE, pollGeneration: 4 }, 0);
        expect(bumpPollGeneration).toHaveBeenCalledWith('t-1', 'job-1', 4);
    });

    it('uses the higher of the record and stored-payload generations', async () => {
        getJob.mockResolvedValue(
            job({
                pollGeneration: 1,
                providerInvocations: [
                    { status: 'InProgress', wake: { ...WAKE, pollGeneration: 6 } },
                ],
            }),
        );
        await wake(event());
        expect(requeueJob).toHaveBeenCalledWith({ ...WAKE, pollGeneration: 7 }, 0);
    });

    it('sends before it bumps, so a lost bump never strands the job', async () => {
        getJob.mockResolvedValue(job({ pollGeneration: 2 }));
        await wake(event());
        expect(requeueJob.mock.invocationCallOrder[0]).toBeLessThan(
            bumpPollGeneration.mock.invocationCallOrder[0],
        );
    });

    it('still reports woken when the bump fails; both messages stay valid', async () => {
        // The record stays at 2, so the new message (3) and the old backstop (<= 2)
        // are both accepted by the worker's `pollGeneration <= payload` check.
        getJob.mockResolvedValue(job({ pollGeneration: 2 }));
        bumpPollGeneration.mockRejectedValue(new Error('throttled'));
        expect(await wake(event())).toBe('woken');
        expect(requeueJob).toHaveBeenCalledTimes(1);
    });

    it('does not bump when the send fails, and surfaces the failure for redelivery', async () => {
        getJob.mockResolvedValue(job());
        requeueJob.mockRejectedValue(new Error('sqs down'));
        await expect(wake(event())).rejects.toThrow('sqs down');
        expect(bumpPollGeneration).not.toHaveBeenCalled();
    });

    it('ignores pipeline callbacks and other sources', async () => {
        expect(await wake(event({ event_source: 'media-lake.nodes' }))).toBe(
            'ignored:not_models_callback',
        );
        expect(await wake({ ...event(), source: 'media-lake.connectors' })).toBe(
            'ignored:not_models_callback',
        );
        expect(getJob).not.toHaveBeenCalled();
    });

    it('leaves finished jobs alone', async () => {
        getJob.mockResolvedValue(job({ status: 'succeeded' }));
        expect(await wake(event())).toBe('ignored:terminal');
        expect(requeueJob).not.toHaveBeenCalled();
        // A finished job's generation is never bumped.
        expect(bumpPollGeneration).not.toHaveBeenCalled();
    });

    it('refuses a stored payload naming another job', async () => {
        getJob.mockResolvedValue(
            job({
                providerInvocations: [{ status: 'InProgress', wake: { ...WAKE, jobId: 'job-2' } }],
            }),
        );
        expect(await wake(event())).toBe('ignored:no_wake_payload');
        expect(requeueJob).not.toHaveBeenCalled();
    });

    it('drops a callback that names another provider request', async () => {
        getJob.mockResolvedValue(
            job({
                providerInvocations: [
                    {
                        itemId: 'higgsfield-queue',
                        invocationArn: 'req-1',
                        status: 'InProgress',
                        wake: WAKE,
                    },
                ],
            }),
        );
        expect(await wake(event({ fields: { request_id: 'req-OTHER' } }))).toBe(
            'ignored:request_mismatch',
        );
        expect(requeueJob).not.toHaveBeenCalled();
        expect(await wake(event({ fields: { request_id: 'req-1' } }))).toBe('woken');
    });

    it('uses the signed fal request id when the body carries none', async () => {
        getJob.mockResolvedValue(
            job({
                providerInvocations: [
                    {
                        itemId: 'fal-queue',
                        invocationArn: 'req-1',
                        status: 'InProgress',
                        wake: WAKE,
                    },
                ],
            }),
        );
        expect(await wake(event({ sender_delivery_id: 'req-2' }))).toBe('ignored:request_mismatch');
    });

    it('unknown job', async () => {
        getJob.mockResolvedValue(null);
        expect(await wake(event())).toBe('ignored:unknown_job');
    });
});
