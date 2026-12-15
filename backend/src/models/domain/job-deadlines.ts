/**
 * How long a job may legitimately take before it is considered lost.
 *
 * One flat deadline does not work, and getting it wrong is dangerous in both
 * directions. Too short and a healthy job is declared dead — the read routes
 * report it failed and the sweeper writes that failure down, failing a pipeline
 * whose provider work is still running and still being billed. Too long and a job
 * whose worker died sits in `processing` for its whole 90-day TTL with nothing
 * waiting on it ever being told.
 *
 * So each deadline is DERIVED from the mechanism that actually bounds that kind of
 * job, not chosen. The embedding constants below are the ones the re-drive loop
 * itself uses, imported by `embed-processor.ts` from here rather than declared
 * there, so the bound and the deadline cannot drift apart — which is exactly how a
 * flat 15-minute deadline came to be applied to a job type that can legitimately
 * run for an hour and a half.
 *
 */

import type { InvocationType } from './events.js';

/**
 * The worker's Lambda ceiling.
 *
 * Any job that must complete inside a single invocation cannot outlive this, so a
 * job of that kind still `processing` past it has lost its worker.
 */
export const WORKER_MAX_RUNTIME_MS = 15 * 60 * 1000;

/**
 * How many times the embedding poll loop will pick a job up before giving up.
 *
 * Consumed by `embed-processor.ts`. Lives here because the job deadline is a
 * function of it.
 */
export const EMBED_MAX_POLL_ATTEMPTS = 100;

/** Delay between embedding re-drives, in seconds. Also consumed by the processor. */
export const EMBED_REQUEUE_DELAY_SECONDS = 60;

/**
 * How many times the audio poll loop will pick a job up before giving up.
 *
 * Consumed by the audio processors. Source separation on a full-length asset is
 * minutes of GPU wall clock, and a scale-to-zero endpoint adds a cold start of
 * several more before the first byte is read — so the bound is generous by
 * design: 120 pickups a minute apart is two hours, which comfortably covers the
 * worst realistic case (a 2-hour DJ mix with no region cropping to help) while
 * still being a bound rather than "forever".
 */
export const AUDIO_MAX_POLL_ATTEMPTS = 120;

/** Delay between audio re-drives, in seconds. */
export const AUDIO_REQUEUE_DELAY_SECONDS = 60;

/**
 * How many times the batch-transcription poll loop will pick a job up.
 *
 * Consumed by `processors/transcribe.ts`. Amazon Transcribe runs the job outside
 * any Lambda of ours, and its runtime scales with media length: tens of seconds
 * for a short clip, but a multi-hour recording legitimately takes far longer. 90
 * pickups 20 seconds apart is 30 minutes, which covers realistic media while
 * staying a bound rather than "forever".
 *
 * The delay is shorter than the audio-analysis one because the common case is a
 * 15-40 second job — a 60-second first re-drive would triple the latency of the
 * typical transcription for no benefit.
 */
export const TRANSCRIBE_MAX_POLL_ATTEMPTS = 90;

/** Delay between batch-transcription re-drives, in seconds. */
export const TRANSCRIBE_REQUEUE_DELAY_SECONDS = 20;

/**
 * TwelveLabs Pegasus analysis tasks.
 *
 * TwelveLabs analyzes up to two hours of video per task and bills each segment
 * definition as a full pass, so a long programme with several definitions runs
 * for tens of minutes. 30 s between polls x 180 polls = 90 minutes of provider
 * time, after which the job fails with PEGASUS_TASK_TIMEOUT naming the task.
 */
export const VIDEO_ANALYSIS_MAX_POLL_ATTEMPTS = 180;
export const VIDEO_ANALYSIS_REQUEUE_DELAY_SECONDS = 30;

/**
 * Pickups of a Pegasus job on Amazon Bedrock before throttling is reported as such.
 *
 * Bedrock Pegasus has no task to poll: a pickup either runs the whole analysis or is
 * refused before it starts (throttled, unavailable), and only the second kind is
 * re-driven. Ten pickups 30 s apart rides out a burst of five minutes; past that the
 * job fails naming the throttling rather than queueing for the TwelveLabs poll
 * budget of an hour and a half.
 */
export const BEDROCK_PEGASUS_MAX_ATTEMPTS = 10;

/**
 * AudioShake tasks: one `POST /tasks`, then a re-drive per poll until every target
 * is terminal and its outputs are copied into S3.
 *
 * AudioShake says most tasks finish in seconds to minutes, so the delay is 20 s —
 * the same backstop the queued-media path polls at (`POLL_DELAY_SECONDS`) — rather
 * than the SageMaker loop's minute, which would add most of a minute to a task that
 * took ten seconds. The task's webhook only wakes the job on the FIRST target to
 * finish (its URL is single-use), so this backstop also carries every later target.
 *
 * 400 pickups is 2 h 13 min of polling at the full delay. The cap is generous
 * because pickups are not all 20 s apart: once a task is done its stems are copied
 * in resumable steps, each re-driven with no delay, and every one of those counts
 * here too. A first sizing, to be re-sized from a timing probe
 * (processing time per audio minute for separation and `multi_voice`).
 */
export const AUDIOSHAKE_REQUEUE_DELAY_SECONDS = 20;
export const AUDIOSHAKE_MAX_POLL_ATTEMPTS = 400;

/**
 * The invocation types an AudioShake task serves, and so the types that take the
 * AudioShake bound when the provider is `audioshake`: separation, the
 * three analysis modes, and lyric transcription and alignment.
 *
 * The analysis types are AudioShake-only, so on any other provider they fall through
 * to the worker ceiling below — their processor refuses such a job on its first
 * pickup, so there is no long-running work for a longer bound to protect.
 * Transcription and alignment are not: on Amazon Transcribe and the in-account
 * aligner they keep the bounds below, because the provider is checked first.
 */
export const AUDIOSHAKE_ASYNC_TYPES: ReadonlySet<InvocationType> = new Set<InvocationType>([
    'audio_separation',
    'audio_diarization',
    'music_detection',
    'music_identification',
    'audio_transcription',
    'audio_alignment',
]);

/** The invocation types served by an asynchronous SageMaker endpoint. */
const AUDIO_ASYNC_TYPES: ReadonlySet<InvocationType> = new Set([
    'audio_separation',
    'audio_structure',
]);

/**
 * Slack added to every derived deadline.
 *
 * Absorbs queue wait, cold starts and clock skew between the writer and the
 * reader. Generous on purpose: the cost of being late to declare a job dead is a
 * delayed failure, while the cost of being early is killing live work.
 */
const DEADLINE_SLACK_MS = 5 * 60 * 1000;

/**
 * The deadline for a job of this type, in milliseconds from submission.
 *
 * `embedding` is the exception and the reason this function exists. TwelveLabs
 * Marengo has no synchronous entry point, so the worker starts a provider
 * invocation and re-drives its own message until it finishes: up to
 * `EMBED_MAX_POLL_ATTEMPTS` pickups a `EMBED_REQUEUE_DELAY_SECONDS` apart, which
 * is an hour and forty minutes of entirely legitimate runtime. It is bounded, so
 * it gets a deadline — just one derived from its own loop rather than from a
 * Lambda timeout it never has to respect.
 *
 * The audio-analysis types work the same way for the same reason: a SageMaker
 * asynchronous endpoint runs the model outside any Lambda, so their deadline comes
 * from their own re-drive bound rather than from `WORKER_MAX_RUNTIME_MS` — which
 * would declare a perfectly healthy 20-minute separation job dead at 15.
 */
export function deadlineMsFor(invocationType: InvocationType, providerId?: string): number {
    if (invocationType === 'embedding') {
        return (
            EMBED_MAX_POLL_ATTEMPTS * EMBED_REQUEUE_DELAY_SECONDS * 1000 + DEADLINE_SLACK_MS
        );
    }
    // Before the SageMaker branch below, which serves the separation type too: an
    // AudioShake task — separation or analysis — runs on AudioShake's platform,
    // bounded by its own poll loop, not by an in-account endpoint's.
    if (providerId === 'audioshake' && AUDIOSHAKE_ASYNC_TYPES.has(invocationType)) {
        return (
            AUDIOSHAKE_MAX_POLL_ATTEMPTS * AUDIOSHAKE_REQUEUE_DELAY_SECONDS * 1000 +
            DEADLINE_SLACK_MS
        );
    }
    if (AUDIO_ASYNC_TYPES.has(invocationType)) {
        return (
            AUDIO_MAX_POLL_ATTEMPTS * AUDIO_REQUEUE_DELAY_SECONDS * 1000 + DEADLINE_SLACK_MS
        );
    }
    // Batch transcription is the third re-drive loop, for the same reason: Amazon
    // Transcribe runs the job in its own service, so the worker submits and polls
    // rather than holding it open. Its bound is its own, because its runtime scales
    // with media length rather than with endpoint cold starts.
    if (invocationType === 'audio_transcription') {
        // A self-hosted (internal) transcription model is served by a SageMaker async
        // endpoint, so it takes the AUDIO SageMaker bound (two hours) rather than the
        // Amazon Transcribe one: a 90-minute window on a scale-to-zero GPU adds a cold
        // start to minutes of generation, which the 30-minute Transcribe budget would
        // declare dead while it was still running. AudioShake is handled above; this
        // leaves Amazon Transcribe on its own bound below.
        if (providerId === 'internal') {
            return (
                AUDIO_MAX_POLL_ATTEMPTS * AUDIO_REQUEUE_DELAY_SECONDS * 1000 + DEADLINE_SLACK_MS
            );
        }
        return (
            TRANSCRIBE_MAX_POLL_ATTEMPTS * TRANSCRIBE_REQUEUE_DELAY_SECONDS * 1000 +
            DEADLINE_SLACK_MS
        );
    }
    // The fourth re-drive loop: a TwelveLabs analysis task runs in TwelveLabs'
    // platform, and its bound is derived from the poll loop that drives it. The same
    // job type on Amazon Bedrock is ONE call inside the worker, so it gets the
    // worker's ceiling: the 95-minute task budget would leave a lost worker unnoticed
    // for an hour and a half. A throttling re-drive moves the deadline on with the
    // usual heartbeat.
    if (invocationType === 'video_analysis') {
        if (providerId === 'bedrock') return WORKER_MAX_RUNTIME_MS + DEADLINE_SLACK_MS;
        return (
            VIDEO_ANALYSIS_MAX_POLL_ATTEMPTS * VIDEO_ANALYSIS_REQUEUE_DELAY_SECONDS * 1000 +
            DEADLINE_SLACK_MS
        );
    }
    // A self-hosted image model runs on a scale-to-zero SageMaker async GPU endpoint, the
    // same re-drive loop as audio analysis: a cold start alone can exceed the worker's
    // ceiling.
    if (
        (invocationType === 'image_generation' || invocationType === 'video_generation') &&
        providerId === 'internal'
    ) {
        return AUDIO_MAX_POLL_ATTEMPTS * AUDIO_REQUEUE_DELAY_SECONDS * 1000 + DEADLINE_SLACK_MS;
    }
    // A self-hosted LLM (vllm-async) and Segment Anything (sam-async) run on the same kind
    // of endpoint.
    if (
        invocationType === 'text_generation' ||
        invocationType === 'image_segmentation' ||
        invocationType === 'media_upscale'
    ) {
        return AUDIO_MAX_POLL_ATTEMPTS * AUDIO_REQUEUE_DELAY_SECONDS * 1000 + DEADLINE_SLACK_MS;
    }
    // Everything else runs to completion inside one worker invocation.
    return WORKER_MAX_RUNTIME_MS + DEADLINE_SLACK_MS;
}

/** Default for `queueAllowanceMs`: six hours. */
const DEFAULT_QUEUE_ALLOWANCE_MS = 6 * 60 * 60 * 1000;

/**
 * How long a job may wait in the queue before its run deadline starts counting.
 *
 * The deadline catches a LOST worker. A job still queued has no worker to lose: its
 * SQS message is retained for 14 days, and a message that dies lands on the DLQ,
 * whose consumer closes the job. So queue time is not "worker lost", and charging
 * it against the run bound failed a burst-queued `chat` job as JOB_TIMEOUT before
 * any worker had picked it up (queued 32 minutes against a 20-minute bound).
 *
 * The submission deadline adds this allowance; the worker re-derives the run bound
 * from the moment it takes the lease (`pickupDeadlineAt`). Overridable through
 * `ASYNC_JOB_MAX_QUEUE_WAIT_MS` (a positive integer of milliseconds).
 */
export function queueAllowanceMs(): number {
    const raw = process.env.ASYNC_JOB_MAX_QUEUE_WAIT_MS;
    if (raw !== undefined && /^\d+$/.test(raw.trim())) {
        const parsed = Number(raw.trim());
        if (Number.isSafeInteger(parsed) && parsed > 0) return parsed;
    }
    return DEFAULT_QUEUE_ALLOWANCE_MS;
}

/**
 * The deadline to write when a worker takes a job's lease.
 *
 * The run bound counts from pickup: `now + deadlineMsFor(type, provider)`. It never
 * moves the stored deadline EARLIER, so a later pickup cannot shorten a deadline an
 * earlier write (the submission allowance, a heartbeat) already granted. An
 * unparseable stored deadline is ignored rather than trusted.
 */
export function pickupDeadlineAt(
    storedDeadlineAt: string | undefined,
    invocationType: InvocationType,
    providerId?: string,
    now = Date.now(),
): string {
    const fromPickup = now + deadlineMsFor(invocationType, providerId);
    const stored = storedDeadlineAt === undefined ? Number.NaN : Date.parse(storedDeadlineAt);
    return new Date(Number.isNaN(stored) ? fromPickup : Math.max(stored, fromPickup)).toISOString();
}

/**
 * How far to push a re-driven job's deadline on each pickup.
 *
 * The deadline exists to catch a LOST worker — one that ran out of memory or time
 * and wrote nothing. For a job that re-drives itself, the fact that it was picked
 * up again IS the proof the worker is alive, so each pickup moves the deadline out
 * to cover the next cycle: the whole Lambda budget it may spend polling, the delay
 * before the next pickup, and the usual slack.
 *
 * Without this the submission-time deadline from `deadlineMsFor` silently caps a
 * healthy long job. That derivation assumes one pickup a minute, but the embedding
 * poll loop holds each pickup for the worker's full ~14-minute budget before
 * re-driving, so three pickups is 45 minutes, not three — and a Marengo embed of an
 * hour-long episode was still running when the sweeper closed it as "worker lost"
 * at the 105-minute mark. The pickup ceiling (`*_MAX_POLL_ATTEMPTS`) remains the
 * bound on total runtime; the deadline only has to outlive the next cycle.
 */
export function heartbeatDeadlineMs(requeueDelaySeconds: number): number {
    return WORKER_MAX_RUNTIME_MS + requeueDelaySeconds * 1000 + DEADLINE_SLACK_MS;
}
