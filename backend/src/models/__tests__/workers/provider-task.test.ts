/**
 * The shared provider-task lifecycle: fan-out, persistence before waiting, throttle
 * and transient handling, failure collection, resuming completed units, and the cap.
 */
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from 'vitest';

const mint = vi.fn();
vi.mock('../../infra/webhook-callbacks.js', () => ({
    mintJobCallback: (...a: unknown[]) => mint(...a),
}));

const { runProviderTask, _setTaskClock, _resetTaskClock } =
    await import('../../workers/async-job-worker/provider-task.js');
type Adapter = import('../../workers/async-job-worker/provider-task.js').ProviderTaskAdapter<
    string,
    string[]
>;

class Refused extends Error {
    constructor(
        readonly kind: 'throttled' | 'transient' | 'fatal',
        readonly retryAfter?: number,
    ) {
        super(kind);
    }
}

const PAYLOAD = { tenantId: 't-1', jobId: 'job-1', requestPayload: {} } as never;
let now = 0;
beforeEach(() => {
    now = 1_000_000;
    _setTaskClock(
        async (ms) => {
            now += ms;
        },
        () => now,
    );
    mint.mockReset();
});
afterEach(() => _resetTaskClock());

const handle = (unit: number, status = 'InProgress') =>
    ({
        itemIndex: unit,
        itemId: `u${unit}`,
        invocationArn: `arn-${unit}`,
        outputS3Uri: '',
        status,
    }) as never;

type MockedMethods = 'start' | 'check' | 'completed' | 'cancel';
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyMock = Mock<(...args: any[]) => any>;
type MockAdapter = Omit<Adapter, MockedMethods> & Record<MockedMethods, AnyMock>;

function adapter(over: Partial<Adapter> = {}): MockAdapter {
    return {
        name: 'test',
        units: 3,
        webhook: 'none',
        policy: {
            inlineWaitMs: 30_000,
            resumeWaitMs: 0,
            backoff: { startMs: 5_000, maxMs: 5_000, growth: 1 },
            pollDelaySeconds: 60,
            throttleDelaySeconds: 45,
            maxPickups: 10,
            tailReserveMs: 45_000,
        },
        start: vi.fn(async (unit: number) => ({ state: 'started', handle: handle(unit) })),
        check: vi.fn(async () => ({ state: 'pending', status: 'running' })),
        completed: vi.fn(async (h: { itemIndex: number }) => `done-${h.itemIndex}`),
        cancel: vi.fn(async () => undefined),
        classify: (e: unknown) =>
            e instanceof Refused
                ? e.kind === 'throttled'
                    ? { kind: 'throttled', retryAfterSeconds: e.retryAfter }
                    : { kind: e.kind }
                : { kind: 'fatal' },
        combine: (results: string[]) => results,
        failure: (failed: { reason: string }[]) =>
            new Error(`failed: ${failed.map((f) => f.reason).join('; ')}`),
        timeout: ({ pickups }: { pickups: number }) => new Error(`timeout after ${pickups}`),
        ...over,
    } as never;
}
const ctx = (over: Record<string, unknown> = {}) => ({
    providerInvocations: [],
    pollAttempts: 0,
    remainingMs: 15 * 60_000,
    persistHandles: vi.fn(async (_handles: unknown[]) => undefined),
    ...over,
});

describe('runProviderTask', () => {
    it('starts every unit in order, persisting after each, before any read', async () => {
        const a = adapter();
        const step = ctx();
        const order: string[] = [];
        a.start.mockImplementation(async (unit: number) => {
            order.push(`start ${unit}`);
            return { state: 'started', handle: handle(unit) };
        });
        step.persistHandles.mockImplementation(async (h: unknown[]) => {
            order.push(`persist ${h.length}`);
        });
        a.check.mockImplementation(async () => {
            order.push('check');
            return { state: 'pending', status: 'running' };
        });
        const out = await runProviderTask(a, PAYLOAD, step);
        expect(order.slice(0, 6)).toEqual([
            'start 0',
            'persist 1',
            'start 1',
            'persist 2',
            'start 2',
            'persist 3',
        ]);
        expect(out).toMatchObject({ state: 'pending', requeueDelaySeconds: 60 });
        if (out.state === 'pending') expect(out.providerInvocations).toHaveLength(3);
    });

    it('finishes in the same pickup when every unit completes inside the wait, in unit order', async () => {
        const a = adapter();
        let reads = 0;
        a.check.mockImplementation(async (h: { itemIndex: number }) =>
            ++reads > 3
                ? { state: 'done', result: `r${h.itemIndex}` }
                : { state: 'pending', status: 'running' },
        );
        const out = await runProviderTask(a, PAYLOAD, ctx());
        expect(out).toMatchObject({ state: 'done', output: ['r0', 'r1', 'r2'] });
        if (out.state === 'done')
            expect(out.providerInvocations.map((h) => h.status)).toEqual([
                'Completed',
                'Completed',
                'Completed',
            ]);
    });

    it('a throttled start keeps the units that did start and parks for the rest', async () => {
        const a = adapter();
        a.start.mockImplementation(async (unit: number) => {
            if (unit === 2) throw new Refused('throttled');
            return { state: 'started', handle: handle(unit) };
        });
        const out = await runProviderTask(a, PAYLOAD, ctx());
        expect(out).toMatchObject({ state: 'pending', requeueDelaySeconds: 45 });
        if (out.state === 'pending')
            expect(out.providerInvocations.map((h) => h.itemIndex)).toEqual([0, 1]);
        expect(a.check).not.toHaveBeenCalled();
    });

    it('the next pickup starts only the missing unit and reuses completed ones', async () => {
        const a = adapter();
        a.check.mockResolvedValue({ state: 'done', result: 'fresh' });
        const out = await runProviderTask(
            a,
            PAYLOAD,
            ctx({ providerInvocations: [handle(0, 'Completed'), handle(1)], pollAttempts: 2 }),
        );
        expect(a.start).toHaveBeenCalledTimes(1);
        expect(a.start.mock.calls[0][0]).toBe(2);
        // Unit 0 completed on an earlier pickup: its result is reused, not re-read.
        expect(a.completed).toHaveBeenCalledWith(expect.objectContaining({ itemIndex: 0 }));
        expect(a.check.mock.calls.map((c) => (c[0] as { itemIndex: number }).itemIndex)).toEqual([
            1, 2,
        ]);
        expect(out).toMatchObject({ state: 'done', output: ['done-0', 'fresh', 'fresh'] });
    });

    it('collects every failed unit into one error', async () => {
        const a = adapter();
        a.check.mockImplementation(async (h: { itemIndex: number }) =>
            h.itemIndex === 1
                ? { state: 'pending', status: 'running' }
                : { state: 'failed', reason: `bad ${h.itemIndex}` },
        );
        await expect(runProviderTask(a, PAYLOAD, ctx())).rejects.toThrow('failed: bad 0; bad 2');
    });

    it('a throttled read parks at once for Retry-After; a transient one keeps waiting', async () => {
        const a = adapter({ units: 1 });
        a.check.mockRejectedValueOnce(new Refused('throttled', 120));
        expect(await runProviderTask(a, PAYLOAD, ctx())).toMatchObject({
            state: 'pending',
            requeueDelaySeconds: 120,
        });

        const b = adapter({ units: 1 });
        b.check
            .mockRejectedValueOnce(new Refused('transient'))
            .mockResolvedValue({ state: 'done', result: 'ok' });
        expect(await runProviderTask(b, PAYLOAD, ctx())).toMatchObject({
            state: 'done',
            output: ['ok'],
        });
    });

    it('a fatal error fails the job', async () => {
        const a = adapter({ units: 1 });
        a.start.mockRejectedValue(new Refused('fatal'));
        await expect(runProviderTask(a, PAYLOAD, ctx())).rejects.toThrow('fatal');
    });

    it('start-and-park when the policy has no inline wait', async () => {
        const a = adapter({ units: 1, policy: { ...adapter().policy, inlineWaitMs: 0 } });
        const out = await runProviderTask(a, PAYLOAD, ctx());
        expect(out.state).toBe('pending');
        expect(a.check).not.toHaveBeenCalled();
    });

    it('at the cap: starts nothing, reads once more, cancels what still runs, then fails', async () => {
        const a = adapter({ units: 2 });
        await expect(
            runProviderTask(
                a,
                PAYLOAD,
                ctx({ providerInvocations: [handle(0)], pollAttempts: 10 }),
            ),
        ).rejects.toThrow('timeout after 10');
        expect(a.start).not.toHaveBeenCalled();
        expect(a.check).toHaveBeenCalledTimes(1);
        expect(a.cancel).toHaveBeenCalledTimes(1);
    });

    it('at the cap, work that finished since the last pickup still completes', async () => {
        const a = adapter({ units: 1 });
        a.check.mockResolvedValue({ state: 'done', result: 'late' });
        const out = await runProviderTask(
            a,
            PAYLOAD,
            ctx({ providerInvocations: [handle(0)], pollAttempts: 10 }),
        );
        expect(out).toMatchObject({ state: 'done', output: ['late'] });
    });

    it('a synchronous unit finishes on start with no handle', async () => {
        const a = adapter({ units: 1 });
        a.start.mockResolvedValue({ state: 'done', result: 'sync' });
        const out = await runProviderTask(a, PAYLOAD, ctx());
        expect(out).toEqual({ state: 'done', output: ['sync'], providerInvocations: [] });
    });

    it('caps the re-drive at SQS’s 15-minute maximum', async () => {
        const a = adapter({ units: 1 });
        a.check.mockRejectedValueOnce(new Refused('throttled', 7200));
        expect(await runProviderTask(a, PAYLOAD, ctx())).toMatchObject({
            requeueDelaySeconds: 900,
        });
    });
});

describe('idempotency keys', () => {
    it('is always unit-scoped: {jobId}-{unit}', async () => {
        const { idempotencyKeyFor } =
            await import('../../workers/async-job-worker/provider-task.js');
        expect(idempotencyKeyFor('job-1', 0)).toBe('job-1-0');
        expect(idempotencyKeyFor('job-1', 2)).toBe('job-1-2');
    });

    it('a fan-out never sends two units the same key', async () => {
        const a = adapter();
        await runProviderTask(a, PAYLOAD, ctx());
        const keys = a.start.mock.calls.map(
            (c) => (c[1] as { idempotencyKey: string }).idempotencyKey,
        );
        expect(keys).toEqual(['job-1-0', 'job-1-1', 'job-1-2']);
        expect(new Set(keys).size).toBe(3);
    });

    it('a single-unit task is unit-scoped too', async () => {
        const a = adapter({ units: 1 });
        await runProviderTask(a, PAYLOAD, ctx());
        expect((a.start.mock.calls[0]![1] as { idempotencyKey: string }).idempotencyKey).toBe(
            'job-1-0',
        );
    });
});

describe('runSynchronousTask', () => {
    it('is done on start with nothing persisted', async () => {
        const { runSynchronousTask } =
            await import('../../workers/async-job-worker/provider-task.js');
        const out = await runSynchronousTask(
            PAYLOAD,
            { pollAttempts: 0, remainingMs: 60_000 },
            {
                name: 'sync',
                call: async () => 'image',
                throttled: () => null,
                timeout: () => new Error('timeout'),
            },
        );
        expect(out).toEqual({ state: 'done', output: 'image', providerInvocations: [] });
    });

    it('parks a rate refusal (after Retry-After), fails anything else, and is bounded', async () => {
        const { runSynchronousTask, SYNC_THROTTLE_MAX_PICKUPS } =
            await import('../../workers/async-job-worker/provider-task.js');
        const task = (error: Error) => ({
            name: 'sync',
            call: vi.fn(async () => {
                throw error;
            }),
            throttled: (e: unknown) =>
                (e as Error).message === 'rate' ? { retryAfterSeconds: 45 } : null,
            timeout: (n: number) => new Error(`refused ${n} times`),
        });
        expect(
            await runSynchronousTask(
                PAYLOAD,
                { pollAttempts: 0, remainingMs: 60_000 },
                task(new Error('rate')),
            ),
        ).toEqual({ state: 'pending', providerInvocations: [], requeueDelaySeconds: 45 });
        await expect(
            runSynchronousTask(
                PAYLOAD,
                { pollAttempts: 0, remainingMs: 60_000 },
                task(new Error('bad')),
            ),
        ).rejects.toThrow('bad');
        const capped = task(new Error('rate'));
        await expect(
            runSynchronousTask(
                PAYLOAD,
                { pollAttempts: SYNC_THROTTLE_MAX_PICKUPS, remainingMs: 60_000 },
                capped,
            ),
        ).rejects.toThrow(`refused ${SYNC_THROTTLE_MAX_PICKUPS} times`);
        expect(capped.call).not.toHaveBeenCalled();
    });
});
