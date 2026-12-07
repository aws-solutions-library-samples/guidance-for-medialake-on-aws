/**
 * SQS adapter for async job submission.
 *
 * Singleton SQS client sends job payloads to the async job queue.
 * Queue URL is read from the ASYNC_JOB_QUEUE_URL environment variable.
 *
 */

import { SQSClient, SendMessageCommand } from '@aws-sdk/client-sqs';
import type { CallerContext } from '../domain/events.js';
import { Logger } from '@aws-lambda-powertools/logger';
import type { InvocationType } from '../domain/events.js';

const logger = new Logger({ serviceName: 'models-sqs-client' });

// ─── Singleton Client ─────────────────────────────────────────────────

const client = new SQSClient({});
const QUEUE_URL = process.env.ASYNC_JOB_QUEUE_URL ?? '';

// ─── Types ────────────────────────────────────────────────────────────

/**
 * What travels on the queue.
 *
 * `requestPayload` is OPTIONAL and new work should omit it. SQS caps a message at
 * 256 KB, and duplicating the request into the message put an arbitrary ceiling
 * on a job: a long-context invoke or a 100-input batch can exceed it, and the
 * send fails with the job row already written and saying `queued`, so nothing
 * would ever process it. The job record is the single source of the request —
 * the worker reads it back, as the embedding path already did for its provider
 * handles — and the message only has to say WHICH job to run.
 *
 * The field is kept for messages already on the queue at deploy time. A worker
 * that finds it absent reads the record; a worker that finds it present may use
 * it. Once no in-flight message carries one it can be deleted.
 */
export interface JobPayload {
    jobId: string;
    tenantId: string;
    userId: string;
    logicalModelId: string;
    aliasId: string | null;
    routeIndex: number | null;
    provider: string;
    providerModelId: string;
    region: string;
    invocationType: InvocationType;
    /**
     * Who submitted the job, carried so the ledger row the WORKER writes can be
     * attributed to them.
     *
     * The header only exists on the submitting request; by the time the worker runs,
     * minutes later, there is no request to read it from. Without carrying it, every
     * asynchronous invocation — all image, audio and video generation — was recorded
     * as "Unattributed" however the submitter identified itself.
     */
    sourceService?: string;
    callerContext?: CallerContext;
    requestPayload?: Record<string, unknown>;
    /**
     * Re-drive generation this message was sent with (see `application/job-redrive.ts`).
     *
     * Absent on the initial enqueue, which is always accepted. A worker drops a
     * message whose generation is below the job record's `pollGeneration`: a newer
     * re-drive exists and will run the next step.
     */
    pollGeneration?: number;
}

/**
 * A payload whose request has been read back from the job record.
 *
 * Processors take this rather than {@link JobPayload} so "the request is present"
 * is a type-level fact established once, at the point of hydration, instead of a
 * non-null assertion repeated in every processor.
 */
export type HydratedJobPayload = JobPayload & {
    requestPayload: Record<string, unknown>;
};

/**
 * Longest delay SQS accepts on a single message (15 minutes).
 *
 * The re-drive delay is clamped to this rather than validated, so a caller
 * asking for a longer wait gets the longest available wait instead of an
 * `InvalidParameterValue` that fails the whole job.
 */
const MAX_DELAY_SECONDS = 900;

// ─── Operations ───────────────────────────────────────────────────────

/**
 * Submit a job payload to the SQS async job queue.
 *
 * No `MessageGroupId`: the queue is a standard queue (ManagedQueue defaults to
 * `fifo=False` and the models service does not override it), and that parameter
 * is only valid for FIFO queues. Ordering per job is not needed — each job is a
 * single self-contained message.
 */
export async function submitJob(jobPayload: JobPayload): Promise<string> {
    const result = await client.send(
        new SendMessageCommand({
            QueueUrl: QUEUE_URL,
            MessageBody: JSON.stringify(jobPayload),
        }),
    );

    logger.info('Job submitted to SQS', {
        jobId: jobPayload.jobId,
        tenantId: jobPayload.tenantId,
        invocationType: jobPayload.invocationType,
        messageId: result.MessageId,
    });

    return result.MessageId ?? '';
}

/**
 * Re-enqueue a job that has not finished, after a delay.
 *
 * This is how an asynchronous provider invocation outlives a single Lambda. The
 * alternative — blocking in the worker until the provider finishes — cannot work:
 * a video embedding routinely runs longer than the worker's 5-minute budget, and
 * Bedrock publishes no EventBridge event for `StartAsyncInvoke` that could wake us
 * instead. Re-driving keeps the worker stateless and bounds each invocation, while
 * the job record carries the provider handles forward so the next pickup resumes
 * the same provider work rather than starting new work.
 *
 * Returning the message to the queue by *throwing* would also re-drive it, but
 * would count against `maxReceiveCount` and land the job on the DLQ after three
 * polls. An explicit delayed send is a fresh message, so a long-running job is
 * never mistaken for a failing one.
 */
export async function requeueJob(jobPayload: JobPayload, delaySeconds: number): Promise<string> {
    const delay = Math.max(0, Math.min(Math.round(delaySeconds), MAX_DELAY_SECONDS));
    const result = await client.send(
        new SendMessageCommand({
            QueueUrl: QUEUE_URL,
            MessageBody: JSON.stringify(jobPayload),
            DelaySeconds: delay,
        }),
    );

    logger.info('Job re-queued for continued polling', {
        jobId: jobPayload.jobId,
        tenantId: jobPayload.tenantId,
        invocationType: jobPayload.invocationType,
        delaySeconds: delay,
        messageId: result.MessageId,
    });

    return result.MessageId ?? '';
}
