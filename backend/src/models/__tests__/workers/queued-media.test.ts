/**
 * The shared queued-media step: one lifecycle for synchronous and queued providers.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mint = vi.fn();
vi.mock('../../infra/webhook-callbacks.js', () => ({
    mintJobCallback: (...a: unknown[]) => mint(...a),
}));

const { MediaGenerationError } = await import('../../infra/fal-media-adapter.js');
const {
    runQueuedMedia,
    inlineWaitSeconds,
    POLL_DELAY_SECONDS,
    POLL_DELAY_WITH_CALLBACK_SECONDS,
    _setClock,
    _resetClock,
} = await import('../../workers/async-job-worker/queued-media.js');
type Adapter = import('../../workers/async-job-worker/queued-media.js').QueuedMediaAdapter;

const PAYLOAD = { tenantId: 't-1', jobId: 'job-1', requestPayload: { prompt: 'x' } } as never;
const RESULT = { kind: 'image', items: [{ url: 'https://cdn/x.png' }], metadata: {} } as never;
const HANDLE = { requestId: 'req-1', statusUrl: 'https://p/status', cancelUrl: 'https://p/cancel' };

let now = 0;
const slept: number[] = [];
beforeEach(() => {
    now = 1_000_000;
    slept.length = 0;
    _setClock(
        async (ms) => {
            slept.push(ms);
            now += ms;
        },
        () => now,
    );
    mint.mockReset();
    delete process.env.MEDIA_INLINE_WAIT_SECONDS_IMAGE;
});
afterEach(() => _resetClock());

function adapter(
    over: Partial<Adapter> = {},
): Adapter & { start: ReturnType<typeof vi.fn>; check: ReturnType<typeof vi.fn> } {
    return {
        itemId: 'p-queue',
        webhook: 'none',
        backoff: { startMs: 2_000, maxMs: 10_000, growth: 1.5 },
        start: vi.fn(async () => ({ state: 'queued', handle: HANDLE })),
        check: vi.fn(async () => ({ state: 'pending', status: 'in_progress' })),
        ...over,
    } as never;
}
const ctx = (over: Record<string, unknown> = {}) => ({
    providerInvocations: [],
    pollAttempts: 0,
    remainingMs: 15 * 60_000,
    ...over,
});

describe('runQueuedMedia', () => {
    it('a synchronous provider finishes on start, with no handle', async () => {
        const a = adapter({
            start: vi.fn(async () => ({ state: 'done', result: RESULT })) as never,
        });
        const out = await runQueuedMedia(a, PAYLOAD, 'image', ctx());
        expect(out).toEqual({ state: 'done', result: RESULT, providerInvocations: [] });
        expect(a.check).not.toHaveBeenCalled();
    });

    it('a fast queued image completes inside the inline window, persisted first', async () => {
        const persisted: unknown[] = [];
        const a = adapter();
        a.check
            .mockResolvedValueOnce({ state: 'pending', status: 'queued' })
            .mockResolvedValueOnce({ state: 'done', result: RESULT });
        const out = await runQueuedMedia(
            a,
            PAYLOAD,
            'image',
            ctx({ persistHandles: async (h: unknown) => persisted.push(h) }),
        );
        expect(out.state).toBe('done');
        // The handle was saved before the wait, so a crash mid-wait resumes it.
        expect(persisted).toHaveLength(1);
        expect(a.start).toHaveBeenCalledTimes(1);
    });

    it('parks after the per-kind budget (image 60 s) and backs off like the provider says', async () => {
        const a = adapter();
        const out = await runQueuedMedia(a, PAYLOAD, 'image', ctx());
        expect(out.state).toBe('pending');
        expect(out.state === 'pending' && out.requeueDelaySeconds).toBe(POLL_DELAY_SECONDS);
        expect(slept.reduce((x, y) => x + y, 0)).toBeLessThanOrEqual(60_000 + 250 * slept.length);
        expect(slept[0]).toBeGreaterThanOrEqual(2_000);
        expect(Math.max(...slept)).toBeLessThanOrEqual(10_250);
    });

    it('video waits only 10 s inline; budgets are overridable', async () => {
        await runQueuedMedia(adapter(), PAYLOAD, 'video', ctx());
        expect(slept.reduce((x, y) => x + y, 0)).toBeLessThan(15_000);
        expect(inlineWaitSeconds('audio')).toBe(300);
        process.env.MEDIA_INLINE_WAIT_SECONDS_IMAGE = '5';
        expect(inlineWaitSeconds('image')).toBe(5);
    });

    it('never waits into the invocation tail', async () => {
        await runQueuedMedia(adapter(), PAYLOAD, 'audio', ctx({ remainingMs: 100_000 }));
        expect(slept.reduce((x, y) => x + y, 0)).toBeLessThan(15_000);
    });

    it('a later pickup reads once and does not resubmit', async () => {
        const a = adapter();
        const existing = {
            itemIndex: 0,
            itemId: 'p-queue',
            invocationArn: 'req-1',
            outputS3Uri: '',
            status: 'InProgress',
            statusUrl: 'https://p/status',
            callbackUrl: 'https://hooks/whk_a',
        };
        const out = await runQueuedMedia(
            a,
            PAYLOAD,
            'image',
            ctx({ providerInvocations: [existing] }),
        );
        expect(a.start).not.toHaveBeenCalled();
        expect(a.check).toHaveBeenCalledTimes(1);
        expect(out.state === 'pending' && out.requeueDelaySeconds).toBe(
            POLL_DELAY_WITH_CALLBACK_SECONDS,
        );
    });

    it('a throttled start parks for Retry-After instead of failing', async () => {
        const a = adapter({
            start: vi.fn(async () => {
                throw new MediaGenerationError('concurrency', {
                    throttled: true,
                    retryAfterSeconds: 45,
                });
            }) as never,
        });
        const out = await runQueuedMedia(a, PAYLOAD, 'image', ctx());
        expect(out).toEqual({ state: 'pending', providerInvocations: [], requeueDelaySeconds: 45 });
    });

    it('a definite failure fails the job', async () => {
        const a = adapter();
        a.check.mockRejectedValue(new MediaGenerationError('nsfw', { statusCode: 422 }));
        await expect(runQueuedMedia(a, PAYLOAD, 'image', ctx())).rejects.toThrow('nsfw');
    });

    it('mints the callback once, saves it before submitting, and reuses it on a retried submit', async () => {
        mint.mockResolvedValue('https://hooks/whk_once');
        const persisted: { callbackUrl?: string; invocationArn: string }[][] = [];
        const a = adapter({
            webhook: 'higgsfield',
            start: vi.fn(async () => {
                throw new Error('network dropped after send');
            }) as never,
        });
        await expect(
            runQueuedMedia(
                a,
                PAYLOAD,
                'image',
                ctx({ persistHandles: async (h: never) => persisted.push(h) }),
            ),
        ).rejects.toThrow();
        expect(mint).toHaveBeenCalledWith(
            expect.objectContaining({ provider: 'higgsfield', jobId: 'job-1' }),
        );
        expect(persisted[0][0]).toMatchObject({
            invocationArn: '',
            callbackUrl: 'https://hooks/whk_once',
        });

        // Redelivery: the pre-submit marker is on the job; no new mint, same URL.
        const b = adapter({ webhook: 'higgsfield' });
        await runQueuedMedia(b, PAYLOAD, 'image', ctx({ providerInvocations: persisted[0] }));
        expect(mint).toHaveBeenCalledTimes(1);
        expect(b.start).toHaveBeenCalledWith({
            webhookUrl: 'https://hooks/whk_once',
            idempotencyKey: 'job-1-0',
        });
    });

    it('cancels the provider request when it gives up at the pickup cap', async () => {
        const cancel = vi.fn(async () => undefined);
        const a = adapter({ cancel } as never);
        const existing = {
            itemIndex: 0,
            itemId: 'p-queue',
            invocationArn: 'req-1',
            outputS3Uri: '',
            status: 'InProgress',
            statusUrl: 'https://p/status',
            cancelUrl: 'https://p/cancel',
        };
        await expect(
            runQueuedMedia(
                a,
                PAYLOAD,
                'video',
                ctx({ providerInvocations: [existing], pollAttempts: 180 }),
            ),
        ).rejects.toThrow(/did not complete/);
        expect(cancel).toHaveBeenCalledWith(
            expect.objectContaining({ requestId: 'req-1', cancelUrl: 'https://p/cancel' }),
        );
    });

    it('no callback for a provider without webhooks', async () => {
        await runQueuedMedia(adapter({ webhook: 'none' }), PAYLOAD, 'image', ctx());
        expect(mint).not.toHaveBeenCalled();
    });
});
