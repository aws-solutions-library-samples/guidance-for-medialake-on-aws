/**
 * One lifecycle for every provider-side task the async worker drives.
 *
 *   start → (done) | (started → inline wait → done | park → wake → check → done)
 *
 * Every provider that runs work outside this Lambda — fal, Higgsfield, Meta and
 * Bedrock media generation, Bedrock and TwelveLabs embeddings, Amazon Transcribe,
 * SageMaker asynchronous endpoints, TwelveLabs Pegasus — goes through this one
 * step. A processor supplies a {@link ProviderTaskAdapter}: how to start one unit of
 * provider work, how to read it, optionally how to cancel it, how to tell "not now"
 * from "no", and its own timing policy. Everything else is here, once:
 *
 * - **Start once.** The handle of each started unit is persisted the moment the
 *   provider accepts it, before any wait, so a worker lost mid-wait resumes the
 *   same request instead of starting (and paying for) another. A unit with a handle
 *   is never started again.
 * - **Fan-out.** A job may need several units (one Marengo invocation per embed
 *   item). Units are started in order, each persisted as it starts; a throttled
 *   start stops the fan-out and parks, and the next pickup starts the rest.
 * - **Inline wait** with the adapter's backoff, bounded by its budget and never
 *   into the invocation's tail, so fast work finishes in the same invocation.
 * - **Park** (`pending`): the runner re-queues the job after the adapter's poll
 *   delay — longer when a provider callback is coming — or after `Retry-After`
 *   when the provider is throttling.
 * - **Wake** on the callback (through the webhooks service) or the backstop poll;
 *   the next pickup re-reads the provider. A callback body is never trusted.
 * - **Bound.** A pickup at the adapter's cap starts nothing new, reads what is
 *   running once more (so finished work is not failed), cancels what is still
 *   running where the provider can, and fails with the adapter's own error.
 *
 * Job-level bookkeeping (lease, deadline heartbeat, pickup count, terminal events)
 * stays in `run-job.ts`; this module only drives the provider.
 *
 * **webhooks (provider callbacks)**
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { ProviderInvocationHandle } from '../../infra/invocation-repository.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import { mintJobCallback } from '../../infra/webhook-callbacks.js';

const logger = new Logger({ serviceName: 'provider-task' });

// ─── Adapter contract ────────────────────────────────────────────────────

export type TaskStart<R> =
    | { state: 'started'; handle: ProviderInvocationHandle }
    | { state: 'done'; result: R; handle?: ProviderInvocationHandle };

export type TaskCheck<R> =
    | { state: 'pending'; status: string; handle?: ProviderInvocationHandle }
    | { state: 'done'; result: R; handle?: ProviderInvocationHandle }
    /** The provider says this unit failed. Collected across units, then {@link ProviderTaskAdapter.failure}. */
    | { state: 'failed'; reason: string; handle?: ProviderInvocationHandle };

/** What an error means for the job. */
export type TaskErrorClass =
    /** "Not now": park, after `retryAfterSeconds` when the provider said. */
    | { kind: 'throttled'; retryAfterSeconds?: number }
    /** A read that says nothing about the work: keep waiting, park at the end. */
    | { kind: 'transient' }
    /** "No": fail the job with this error. */
    | { kind: 'fatal' };

export interface TaskPolicy {
    /** In-process wait after this pickup STARTED work. 0 = start and park. */
    inlineWaitMs: number;
    /** In-process wait on a pickup that only reads. 0 = one read. */
    resumeWaitMs: number;
    /** Polling backoff inside the wait. */
    backoff: { startMs: number; maxMs: number; growth: number; jitterMs?: number };
    /** Re-drive delay when no callback is coming. */
    pollDelaySeconds: number;
    /** Re-drive delay when a callback is coming (the poll only covers a lost one). */
    callbackPollDelaySeconds?: number;
    /** Re-drive delay after a throttle that named no `Retry-After`. */
    throttleDelaySeconds: number | (() => number);
    /** Pickups before the job fails; the job's deadline is derived from the same number. */
    maxPickups: number;
    /** Time left free at the end of the invocation for the result and the job write. */
    tailReserveMs: number;
}

export interface ProviderTaskAdapter<R, O> {
    /** For logs, and the `itemId` of a pre-submit callback marker. */
    name: string;
    /** Units of provider work this job needs (1 except for fan-out). */
    units: number;
    /** Whether the provider can call back: signed (fal), URL-only (Higgsfield) or not. */
    webhook: 'fal' | 'higgsfield' | 'none';
    policy: TaskPolicy;
    /**
     * Start one unit. `idempotencyKey` is stable across redeliveries and distinct per
     * unit ({@link idempotencyKeyFor}); pass it to any provider that accepts one.
     */
    start(
        unit: number,
        ctx: { webhookUrl: string | null; idempotencyKey: string },
    ): Promise<TaskStart<R>>;
    check(handle: ProviderInvocationHandle): Promise<TaskCheck<R>>;
    /**
     * The result of a unit an EARLIER pickup saw complete (fan-out only). Without it
     * the unit is read again.
     */
    completed?(handle: ProviderInvocationHandle): Promise<R>;
    cancel?(handle: ProviderInvocationHandle): Promise<void>;
    classify(error: unknown, phase: 'start' | 'check'): TaskErrorClass;
    /** Fan-in: the job's result from every unit's result, in unit order. */
    combine(results: R[], handles: ProviderInvocationHandle[]): Promise<O> | O;
    /** The error for units the provider reported failed. */
    failure(failed: { handle: ProviderInvocationHandle; reason: string }[]): Error;
    /** The error at the pickup cap. */
    timeout(info: {
        pickups: number;
        lastStatus: string;
        handles: ProviderInvocationHandle[];
    }): Error;
}

// ─── Step context and outcome ────────────────────────────────────────────

export interface TaskStepContext {
    providerInvocations: readonly ProviderInvocationHandle[];
    pollAttempts: number;
    /** Time left in this invocation. */
    remainingMs: number;
    /** Persist handles NOW (mid-step), so a crash cannot lose a placed request. */
    persistHandles?: (handles: ProviderInvocationHandle[]) => Promise<void>;
}

export type TaskOutcome<O> =
    | {
          state: 'pending';
          providerInvocations: ProviderInvocationHandle[];
          requeueDelaySeconds: number;
      }
    | { state: 'done'; output: O; providerInvocations: ProviderInvocationHandle[] };

/** How long a callback URL stays valid. */
const CALLBACK_TTL_SECONDS = 6 * 3600;

// ─── Clock (injectable for tests) ────────────────────────────────────────

let sleepFn = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
let nowFn = () => Date.now();

/** Visible for testing: a fake clock makes the inline wait instant. */
export function _setTaskClock(sleep: (ms: number) => Promise<void>, now: () => number): void {
    sleepFn = sleep;
    nowFn = now;
}

export function _resetTaskClock(): void {
    sleepFn = (ms) => new Promise<void>((resolve) => setTimeout(resolve, ms));
    nowFn = () => Date.now();
}

// ─── The step ────────────────────────────────────────────────────────────

/** The re-drive message without the request body (re-read from the record on pickup). */
function wakePayload(payload: HydratedJobPayload): Record<string, unknown> {
    const { requestPayload: _omitted, ...wake } = payload;
    void _omitted;
    return wake as Record<string, unknown>;
}

function delaySeconds(value: number | (() => number)): number {
    return typeof value === 'function' ? value() : value;
}

/**
 * The idempotency key for one unit's start: `{jobId}-{unit}`, for every task.
 * Unit-scoped because a provider that honours the key returns the SAME request for a
 * repeated key: one key across a fan-out would make every unit after the first
 * resolve to the first unit's request.
 */
export function idempotencyKeyFor(jobId: string, unit: number): string {
    return `${jobId}-${unit}`;
}

/** A unit with a real provider request (not just a pre-submit callback marker). */
function isStarted(handle: ProviderInvocationHandle | undefined): boolean {
    return Boolean(handle && handle.invocationArn);
}

/**
 * Run (or resume) a job's provider work for one pickup.
 *
 * Throws for a definite failure (the adapter's own error class); throttling and
 * transient reads park instead.
 */
export async function runProviderTask<R, O>(
    adapter: ProviderTaskAdapter<R, O>,
    payload: HydratedJobPayload,
    step: TaskStepContext,
): Promise<TaskOutcome<O>> {
    const policy = adapter.policy;
    const atCap = step.pollAttempts >= policy.maxPickups;
    const slots: (ProviderInvocationHandle | undefined)[] = Array.from(
        { length: adapter.units },
        (_, unit) => step.providerInvocations.find((h) => h.itemIndex === unit),
    );
    const results = new Map<number, R>();
    const snapshot = () => slots.filter((h): h is ProviderInvocationHandle => Boolean(h));
    const persist = async () => {
        try {
            await step.persistHandles?.(snapshot());
        } catch (error) {
            // Not fatal here — the runner writes the handles again when it parks — but
            // a crash before then would lose the pointer, so it is loud.
            logger.error('Failed to persist provider handles mid-step', {
                jobId: payload.jobId,
                task: adapter.name,
                error: error instanceof Error ? error.message : String(error),
            });
        }
    };

    // ── Start what has not started ─────────────────────────────────────
    let startedNow = false;
    if (!atCap) {
        for (let unit = 0; unit < adapter.units; unit += 1) {
            const existing = slots[unit];
            if (isStarted(existing)) continue;

            // Reuse the callback minted on an earlier, interrupted pickup.
            let callbackUrl = existing?.callbackUrl ?? null;
            if (!callbackUrl && adapter.webhook !== 'none' && adapter.units === 1) {
                callbackUrl = await mintJobCallback({
                    tenantId: payload.tenantId,
                    jobId: payload.jobId,
                    ttlSeconds: CALLBACK_TTL_SECONDS,
                    provider: adapter.webhook,
                });
                if (callbackUrl) {
                    // Saved BEFORE submitting, so a retried submit reuses the same URL
                    // (Higgsfield's Idempotency-Key covers the webhook URL too).
                    slots[unit] = {
                        itemIndex: unit,
                        itemId: adapter.name,
                        invocationArn: '',
                        outputS3Uri: '',
                        status: 'InProgress',
                        callbackUrl,
                        wake: wakePayload(payload),
                    };
                    await persist();
                }
            }

            let started: TaskStart<R>;
            try {
                started = await adapter.start(unit, {
                    webhookUrl: callbackUrl,
                    idempotencyKey: idempotencyKeyFor(payload.jobId, unit),
                });
            } catch (error) {
                const verdict = adapter.classify(error, 'start');
                if (verdict.kind === 'fatal') throw error;
                // Nothing started for this unit: park and start it on a later pickup.
                logger.warn('Provider refused to start; parking', {
                    jobId: payload.jobId,
                    task: adapter.name,
                    unit,
                    error: error instanceof Error ? error.message : String(error),
                });
                return park(
                    adapter,
                    step,
                    snapshot(),
                    'throttled',
                    verdict.kind === 'throttled' && verdict.retryAfterSeconds !== undefined
                        ? verdict.retryAfterSeconds
                        : delaySeconds(policy.throttleDelaySeconds),
                );
            }

            if (started.state === 'done') {
                // A synchronous provider: finished on start, nothing to resume.
                results.set(unit, started.result);
                slots[unit] = started.handle
                    ? { ...started.handle, status: 'Completed' }
                    : undefined;
                continue;
            }
            slots[unit] = {
                ...started.handle,
                ...(callbackUrl ? { callbackUrl, wake: wakePayload(payload) } : {}),
            };
            startedNow = true;
            await persist();
            logger.info('Provider task started', {
                jobId: payload.jobId,
                task: adapter.name,
                unit,
                requestId: started.handle.invocationArn,
                withCallback: Boolean(callbackUrl),
            });
        }
    }

    // Units an earlier pickup saw complete (fan-out): reuse, do not re-read.
    for (const [unit, handle] of slots.entries()) {
        if (handle?.status === 'Completed' && !results.has(unit) && adapter.completed) {
            results.set(unit, await adapter.completed(handle));
        }
    }

    // ── Wait ───────────────────────────────────────────────────────────
    const budgetMs = atCap ? 0 : startedNow ? policy.inlineWaitMs : policy.resumeWaitMs;
    const anyRunning = slots.some((h, unit) => isStarted(h) && !results.has(unit));
    if (startedNow && budgetMs === 0 && anyRunning) {
        // Start-and-park: a provider whose work takes far longer than a pickup.
        return park(adapter, step, snapshot(), 'started', parkDelay(adapter, snapshot()));
    }

    const deadline =
        nowFn() + Math.max(0, Math.min(budgetMs, step.remainingMs - policy.tailReserveMs));
    let delay = policy.backoff.startMs;
    let lastStatus = 'unknown';
    for (;;) {
        const failed: { handle: ProviderInvocationHandle; reason: string }[] = [];
        let throttledFor: number | null = null;
        for (const [unit, handle] of slots.entries()) {
            if (!handle || !isStarted(handle) || results.has(unit)) continue;
            try {
                const read = await adapter.check(handle);
                const next = read.handle ?? handle;
                if (read.state === 'done') {
                    results.set(unit, read.result);
                    slots[unit] = { ...next, status: 'Completed', wake: undefined };
                } else if (read.state === 'failed') {
                    slots[unit] = { ...next, status: 'Failed', failureMessage: read.reason };
                    failed.push({ handle: next, reason: read.reason });
                } else {
                    slots[unit] = { ...next, status: 'InProgress' };
                    lastStatus = read.status;
                }
            } catch (error) {
                const verdict = adapter.classify(error, 'check');
                if (verdict.kind === 'fatal') throw error;
                // The request is placed and will be billed: a read failure says nothing
                // about the work, so keep the handle and wait (or park).
                logger.warn('Provider status read failed; keeping the request', {
                    jobId: payload.jobId,
                    task: adapter.name,
                    unit,
                    throttled: verdict.kind === 'throttled',
                    error: error instanceof Error ? error.message : String(error),
                });
                if (verdict.kind === 'throttled') {
                    throttledFor =
                        verdict.retryAfterSeconds ?? delaySeconds(policy.throttleDelaySeconds);
                    break;
                }
                lastStatus = 'unreadable';
            }
        }
        if (failed.length > 0) throw adapter.failure(failed);

        if (results.size === adapter.units) {
            const ordered = Array.from(
                { length: adapter.units },
                (_, unit) => results.get(unit) as R,
            );
            return {
                state: 'done',
                output: await adapter.combine(ordered, snapshot()),
                providerInvocations: snapshot(),
            };
        }
        if (throttledFor !== null) {
            return park(adapter, step, snapshot(), 'throttled', throttledFor);
        }
        if (slots.some((h, unit) => !results.has(unit) && !isStarted(h))) {
            // A unit that never started (only at the cap): nothing more to wait for.
            break;
        }
        if (nowFn() + delay > deadline) break;
        await sleepFn(delay + Math.random() * (policy.backoff.jitterMs ?? 250));
        delay = Math.min(delay * policy.backoff.growth, policy.backoff.maxMs);
    }

    return park(adapter, step, snapshot(), lastStatus, parkDelay(adapter, snapshot()));
}

function parkDelay<R, O>(
    adapter: ProviderTaskAdapter<R, O>,
    handles: ProviderInvocationHandle[],
): number {
    const withCallback = handles.some((h) => h.callbackUrl);
    return withCallback && adapter.policy.callbackPollDelaySeconds !== undefined
        ? adapter.policy.callbackPollDelaySeconds
        : adapter.policy.pollDelaySeconds;
}

async function park<R, O>(
    adapter: ProviderTaskAdapter<R, O>,
    step: TaskStepContext,
    handles: ProviderInvocationHandle[],
    lastStatus: string,
    delaySecondsValue: number,
): Promise<TaskOutcome<O>> {
    if (step.pollAttempts >= adapter.policy.maxPickups) {
        // Giving up on work the provider may still be running (and billing): ask it
        // to stop. Best-effort — most providers only cancel queued work.
        if (adapter.cancel) {
            for (const handle of handles) {
                if (isStarted(handle) && handle.status === 'InProgress') {
                    await adapter.cancel(handle).catch(() => undefined);
                }
            }
        }
        throw adapter.timeout({ pickups: step.pollAttempts, lastStatus, handles });
    }
    return {
        state: 'pending',
        providerInvocations: handles,
        // SQS delays at most 15 minutes.
        requeueDelaySeconds: Math.min(900, Math.max(1, Math.round(delaySecondsValue))),
    };
}

// ─── Synchronous providers ───────────────────────────────────────────────

/** Pickups a synchronous call may be refused for rate before the job fails. */
export const SYNC_THROTTLE_MAX_PICKUPS = 20;
/** Re-drive delay after a synchronous refusal that named no `Retry-After`. */
export const SYNC_THROTTLE_DELAY_SECONDS = 30;

/**
 * Run a SYNCHRONOUS provider call on the same lifecycle: one unit that is done on
 * start. Nothing is persisted (there is no provider request to resume), and a call
 * the provider refused for rate or quota parks the job and is made again on a later
 * pickup — at most {@link SYNC_THROTTLE_MAX_PICKUPS} times — instead of failing it.
 * Any other error fails the job, exactly as a direct call did.
 *
 * `throttled` must only accept errors meaning NOTHING ran (see `isProviderThrottle`):
 * the whole call, including any storing it does, is repeated.
 */
export async function runSynchronousTask<R>(
    payload: HydratedJobPayload,
    step: Pick<TaskStepContext, 'pollAttempts' | 'remainingMs'>,
    task: {
        name: string;
        call: () => Promise<R>;
        throttled: (error: unknown) => { retryAfterSeconds?: number } | null;
        timeout: (pickups: number) => Error;
    },
): Promise<TaskOutcome<R>> {
    return runProviderTask<R, R>(
        {
            name: task.name,
            units: 1,
            webhook: 'none',
            policy: {
                inlineWaitMs: 0,
                resumeWaitMs: 0,
                backoff: { startMs: 1_000, maxMs: 1_000, growth: 1 },
                pollDelaySeconds: SYNC_THROTTLE_DELAY_SECONDS,
                throttleDelaySeconds: SYNC_THROTTLE_DELAY_SECONDS,
                maxPickups: SYNC_THROTTLE_MAX_PICKUPS,
                tailReserveMs: 0,
            },
            async start() {
                return { state: 'done', result: await task.call() };
            },
            check() {
                // Unreachable: a synchronous unit records no handle to read.
                throw new Error(`${task.name} has no provider request to read`);
            },
            classify(error) {
                const verdict = task.throttled(error);
                return verdict ? { kind: 'throttled', ...verdict } : { kind: 'fatal' };
            },
            combine: ([result]) => result!,
            failure: ([first]) => new Error(first!.reason),
            timeout: ({ pickups }) => task.timeout(pickups),
        },
        payload,
        { providerInvocations: [], pollAttempts: step.pollAttempts, remainingMs: step.remainingMs },
    );
}
