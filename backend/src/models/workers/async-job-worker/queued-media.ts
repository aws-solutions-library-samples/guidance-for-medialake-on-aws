/**
 * Provider media generation (fal, Higgsfield, Meta Muse Image, Bedrock video) on the
 * shared provider-task lifecycle (`provider-task.ts`).
 *
 * This module is the media-specific layer only: the small {@link QueuedMediaAdapter}
 * contract the media adapters implement (`queued-media-adapters.ts`), the media
 * timing policy, and the `MediaGenerationError` mapping. Starting once, saving the
 * handle before the wait, callbacks, the inline wait, parking, throttling and the
 * pickup cap are the shared runner's.
 *
 * Media policy: the inline wait is per kind (images 60 s, audio 5 min, video 10 s;
 * `MEDIA_INLINE_WAIT_SECONDS_<KIND>`), so a fast generation looks synchronous to its
 * caller whichever transport the provider uses. The backstop poll is 20 s, or 180 s
 * when a callback is coming; at most 180 pickups.
 *
 * **media generation**
 */

import {
    MediaGenerationError,
    type GeneratedMediaKind,
    type MediaGenerationResult,
} from '../../infra/fal-media-adapter.js';
import type { ProviderInvocationHandle } from '../../infra/invocation-repository.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import {
    _resetTaskClock,
    _setTaskClock,
    runProviderTask,
    type ProviderTaskAdapter,
} from './provider-task.js';

// ─── Adapter contract ────────────────────────────────────────────────────

/** A submitted provider request, as persisted between pickups. */
export interface QueuedMediaHandle {
    requestId: string;
    statusUrl: string;
    responseUrl?: string | null;
    cancelUrl?: string | null;
    trustedOrigin?: string | null;
}

export type StartOutcome =
    | { state: 'queued'; handle: QueuedMediaHandle }
    | { state: 'done'; result: MediaGenerationResult };

export type CheckOutcome =
    | { state: 'pending'; status: string }
    | { state: 'done'; result: MediaGenerationResult };

export interface QueuedMediaAdapter {
    /** Marks this provider's request on the job's handles. */
    itemId: string;
    /** How a completion can reach us: a signed callback, a URL-only one, or none. */
    webhook: 'fal' | 'higgsfield' | 'none';
    start(ctx: { webhookUrl: string | null; idempotencyKey: string }): Promise<StartOutcome>;
    check(handle: QueuedMediaHandle): Promise<CheckOutcome>;
    cancel?(handle: QueuedMediaHandle): Promise<void>;
    /** In-process polling backoff, the provider's documented one. */
    backoff: { startMs: number; maxMs: number; growth: number };
}

// ─── Step context and results ────────────────────────────────────────────

export interface QueuedStepContext {
    providerInvocations: ProviderInvocationHandle[];
    pollAttempts: number;
    /** Time left in this invocation; the inline wait never eats into the tail. */
    remainingMs: number;
    /** Persist handles NOW (mid-step), so a crash cannot lose a placed request. */
    persistHandles?: (handles: ProviderInvocationHandle[]) => Promise<void>;
}

export type QueuedStepOutcome =
    | {
          state: 'pending';
          providerInvocations: ProviderInvocationHandle[];
          requeueDelaySeconds: number;
      }
    | {
          state: 'done';
          result: MediaGenerationResult;
          providerInvocations: ProviderInvocationHandle[];
      };

// ─── Tunables ────────────────────────────────────────────────────────────

/** Default inline-wait budget per kind, seconds. Overridable per kind by env. */
export const DEFAULT_INLINE_WAIT_SECONDS: Record<GeneratedMediaKind, number> = {
    image: 60,
    audio: 300,
    video: 10,
};

export function inlineWaitSeconds(kind: GeneratedMediaKind): number {
    const raw = Number(process.env[`MEDIA_INLINE_WAIT_SECONDS_${kind.toUpperCase()}`]);
    return Number.isFinite(raw) && raw >= 0 ? raw : DEFAULT_INLINE_WAIT_SECONDS[kind];
}

/** Backstop re-drive when no callback is coming. */
export const POLL_DELAY_SECONDS = 20;
/** With a callback the webhook is primary; the poll only covers a lost delivery. */
export const POLL_DELAY_WITH_CALLBACK_SECONDS = 180;
/** Park delay when the provider is at a limit and said nothing about when to retry. */
export const THROTTLE_DELAY_SECONDS = 30;
/** Pickup cap for one request (~1 h at 20 s; longer with a callback). */
export const MAX_POLL_ATTEMPTS = 180;
/**
 * Time kept free at the end of the invocation for fetching and storing the result
 * and writing the job: the inline wait stops this far before the Lambda would.
 */
const TAIL_RESERVE_MS = 90_000;

/** Injectable for tests. */
/** Visible for testing: a fake clock makes the inline wait instant. */
export function _setClock(sleep: (ms: number) => Promise<void>, now: () => number): void {
    _setTaskClock(sleep, now);
}

export function _resetClock(): void {
    _resetTaskClock();
}

// ─── Handles ─────────────────────────────────────────────────────────────

function toHandle(
    adapter: QueuedMediaAdapter,
    request: QueuedMediaHandle,
): ProviderInvocationHandle {
    return {
        itemIndex: 0,
        itemId: adapter.itemId,
        invocationArn: request.requestId,
        outputS3Uri: '',
        status: 'InProgress',
        statusUrl: request.statusUrl,
        ...(request.responseUrl ? { responseUrl: request.responseUrl } : {}),
        ...(request.cancelUrl ? { cancelUrl: request.cancelUrl } : {}),
        ...(request.trustedOrigin ? { trustedOrigin: request.trustedOrigin } : {}),
    };
}

export function fromHandle(handle: ProviderInvocationHandle): QueuedMediaHandle {
    return {
        requestId: handle.invocationArn,
        statusUrl: handle.statusUrl ?? '',
        responseUrl: handle.responseUrl ?? null,
        cancelUrl: handle.cancelUrl ?? null,
        trustedOrigin: handle.trustedOrigin ?? null,
    };
}

/** A media adapter as a generic provider task (one unit, media policy and errors). */
function asProviderTask(
    adapter: QueuedMediaAdapter,
    kind: GeneratedMediaKind,
): ProviderTaskAdapter<MediaGenerationResult, MediaGenerationResult> {
    return {
        name: adapter.itemId,
        units: 1,
        webhook: adapter.webhook,
        policy: {
            inlineWaitMs: inlineWaitSeconds(kind) * 1000,
            resumeWaitMs: 0,
            backoff: adapter.backoff,
            pollDelaySeconds: POLL_DELAY_SECONDS,
            callbackPollDelaySeconds: POLL_DELAY_WITH_CALLBACK_SECONDS,
            throttleDelaySeconds: THROTTLE_DELAY_SECONDS,
            maxPickups: MAX_POLL_ATTEMPTS,
            tailReserveMs: TAIL_RESERVE_MS,
        },
        async start(_unit, ctx) {
            const started = await adapter.start(ctx);
            return started.state === 'done'
                ? { state: 'done', result: started.result }
                : { state: 'started', handle: toHandle(adapter, started.handle) };
        },
        async check(handle) {
            return adapter.check(fromHandle(handle));
        },
        ...(adapter.cancel
            ? { cancel: (handle: ProviderInvocationHandle) => adapter.cancel!(fromHandle(handle)) }
            : {}),
        classify(error, phase) {
            if (!(error instanceof MediaGenerationError)) return { kind: 'fatal' };
            if (error.throttled) {
                return {
                    kind: 'throttled',
                    ...(error.retryAfterSeconds !== undefined
                        ? { retryAfterSeconds: error.retryAfterSeconds }
                        : {}),
                };
            }
            // A failed submit is the provider's answer; a failed READ of a placed
            // request says nothing about the generation, so keep waiting.
            return phase === 'check' && error.retryable ? { kind: 'transient' } : { kind: 'fatal' };
        },
        combine: ([result]) => result!,
        failure: ([first]) =>
            new MediaGenerationError(
                `provider request ${first!.handle.invocationArn} failed: ${first!.reason}`,
                {
                    statusCode: 502,
                },
            ),
        timeout: ({ handles, lastStatus }) =>
            new MediaGenerationError(
                `provider request ${handles[0]?.invocationArn || '(not accepted)'} did not complete within ` +
                    `${MAX_POLL_ATTEMPTS} pickups (last status ${lastStatus})`,
                { statusCode: 504 },
            ),
    };
}

// ─── The step ────────────────────────────────────────────────────────────

/**
 * Run (or resume) one provider media request for a job, on the shared provider-task
 * lifecycle (`provider-task.ts`).
 *
 * Throws `MediaGenerationError` for a definite failure (the provider refused or
 * failed the generation); transient read failures and throttling park instead.
 */
export async function runQueuedMedia(
    adapter: QueuedMediaAdapter,
    payload: HydratedJobPayload,
    kind: GeneratedMediaKind,
    step: QueuedStepContext,
): Promise<QueuedStepOutcome> {
    // Media jobs have one request; ignore any handle another adapter left.
    const own = step.providerInvocations.filter((h) => h.itemId === adapter.itemId);
    const outcome = await runProviderTask(asProviderTask(adapter, kind), payload, {
        ...step,
        providerInvocations: own,
    });
    if (outcome.state === 'pending') return outcome;
    return {
        state: 'done',
        result: outcome.output,
        providerInvocations: outcome.providerInvocations,
    };
}
