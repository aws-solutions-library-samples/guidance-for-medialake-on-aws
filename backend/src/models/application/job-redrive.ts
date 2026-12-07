/**
 * Re-drive a parked job with a poll generation token.
 *
 * A parked provider job can have more than one delayed SQS message in flight: the
 * worker's backstop poll and, when the provider calls back, an immediate wake. The
 * lease stops two of them running at once, but without a token the older backstop
 * still fires later and costs a pickup (and a provider status call) for nothing.
 *
 * Every re-drive therefore:
 *
 * 1. reads the current generation `G` from the record it already holds,
 * 2. SENDS the message carrying `pollGeneration = G+1`,
 * 3. then raises the record's generation to `max(current, G+1)`, conditioned on
 *    the job being unfinished.
 *
 * Send-before-bump is load-bearing. If the bump is lost (fault, throttle, crash),
 * the record is still at `G`, so BOTH the new message (`G+1`) and any older one
 * (`<= G`) remain valid — the job is never stranded with no acceptable message. The
 * reverse order could raise the record past every message in flight and then fail
 * to send, leaving a job nothing will ever pick up. A pickup that arrives before the
 * bump lands is accepted too, because `record <= payload` holds.
 *
 * The worker drops a message whose generation is below the record's in the same
 * conditional write that takes the lease (see `markProcessing`'s
 * `payloadGeneration`). Messages with no generation (initial enqueue) are always
 * accepted.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { bumpPollGeneration } from '../infra/invocation-repository.js';
import { requeueJob, type JobPayload } from '../infra/sqs-client.js';

const logger = new Logger({ serviceName: 'models-job-redrive' });

export interface RedriveResult {
    messageId: string;
    /** The generation the sent message carries. */
    generation: number;
    /** Whether the record's generation was raised by this call. */
    bumped: boolean;
}

/**
 * Send a re-drive message one generation above `currentGeneration`, then bump.
 *
 * A failed SEND propagates (nothing was re-driven; the caller decides). A failed
 * BUMP is logged and swallowed: the message is already on the queue and valid, and
 * failing the caller would only cause a redelivery that sends yet another one.
 */
export async function redriveJob(
    payload: JobPayload,
    currentGeneration: number,
    delaySeconds: number,
): Promise<RedriveResult> {
    const generation = Math.max(0, Math.trunc(currentGeneration)) + 1;
    const messageId = await requeueJob({ ...payload, pollGeneration: generation }, delaySeconds);

    let bumped = false;
    try {
        bumped = await bumpPollGeneration(payload.tenantId, payload.jobId, generation);
    } catch (error) {
        logger.warn('Re-drive sent but the poll generation bump failed; older messages stay valid', {
            jobId: payload.jobId,
            generation,
            error: String(error),
        });
    }
    return { messageId, generation, bumped };
}

/** The highest generation known for a job from its record and the message in hand. */
export function currentPollGeneration(
    record: { pollGeneration: number } | null | undefined,
    payload?: { pollGeneration?: number },
): number {
    // A message without a generation is an initial enqueue (generation 0).
    return Math.max(record ? record.pollGeneration : 0, payload?.pollGeneration ?? 0);
}
