/**
 * Dead-letter consumer for the models async job queue.
 *
 * A job only reaches a terminal state because the worker put it there. When the
 * worker cannot — out of memory, killed at the 15-minute timeout, or an
 * unhandled fault — nothing is written, so the record keeps saying `processing`
 * and the SQS message is redelivered until `maxReceiveCount` is exhausted and it
 * lands here. Without this consumer that was the end of it: the job stayed
 * `processing` for its 90-day TTL, and any pipeline waiting on it waited out its
 * own task timeout to learn nothing.
 *
 * The deadline rule in `domain/job-status.ts` makes a READ of such a job report
 * `failed`, but that is inference at read time and it does not notify anybody. This
 * writes the failure down and publishes the terminal events, so a paused Step
 * Functions execution is resumed promptly with a real reason.
 *
 * Deliberately minimal. It runs after something has already gone wrong, so it
 * touches only the job record and the event bus — no provider calls, no S3, nothing
 * that could fail in the same way the worker just did.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { Tracer } from '@aws-lambda-powertools/tracer';
import { Metrics, MetricUnit } from '@aws-lambda-powertools/metrics';
import { MODELS_METRICS_NAMESPACE } from '../../infra/metrics.js';
import middy from '@middy/core';
import type { SQSBatchResponse, SQSEvent, SQSRecord } from 'aws-lambda';
import { backgroundMiddleware } from '@medialake/utilities';
import { announceJobFailure, type JobIdentity } from '../../application/job-lifecycle.js';
import {
    getJob,
    JobTransitionError,
    markFailed,
} from '../../infra/invocation-repository.js';
import type { JobPayload } from '../../infra/sqs-client.js';

const logger = new Logger({ serviceName: 'models-async-job-dlq' });
const tracer = new Tracer({ serviceName: 'models-async-job-dlq' });
const metrics = new Metrics({
    namespace: MODELS_METRICS_NAMESPACE,
    serviceName: 'models-async-job-dlq',
});

const FAILURE = {
    code: 'WORKER_FAILED',
    message:
        'The worker did not complete this job after repeated attempts. It may have run out ' +
        'of memory or exceeded its time limit. Resubmit the request.',
} as const;

/**
 * Finalise one dead-lettered job. Returns normally when the message is done with
 * (finalised, or nothing can ever be done for it); throws when it must be retried.
 */
async function finaliseRecord(record: SQSRecord): Promise<void> {
    let payload: JobPayload;
    try {
        payload = JSON.parse(record.body);
    } catch (error) {
        // A body that will not parse cannot be correlated to a job. Nothing can
        // be done for it and rethrowing would only cycle it back here.
        logger.error('Unparseable dead-letter message; dropping', {
            messageId: record.messageId,
            error: String(error),
        });
        return;
    }

    const { tenantId, jobId } = payload;
    logger.warn('Finalising a job whose worker never completed it', {
        jobId,
        tenantId,
        invocationType: payload.invocationType,
    });

    // A failed read is retried, not read as "no record": dropping the message on
    // a throttle would leave the job `processing` with nothing left to close it
    // but the sweeper.
    const existing = await getJob(tenantId, jobId);
    if (!existing) {
        logger.error('Dead-lettered job has no record; nothing to finalise', {
            jobId,
            tenantId,
        });
        return;
    }

    if (existing.status === 'succeeded' || existing.status === 'failed') {
        // The job finished and the message was dead-lettered for some other
        // reason. Overwriting a recorded outcome would be worse than doing
        // nothing — a succeeded job must not be reported as failed.
        logger.info('Dead-lettered job already reached a terminal state; leaving it', {
            jobId,
            status: existing.status,
        });
        return;
    }

    try {
        // Refused while a worker's lease is live. A message reaches the DLQ after
        // its receive count runs out, not because its worker died: a parked job's
        // backstop poll and a wake can both be in flight, and the one dead-lettered
        // may belong to a job another worker is running right now. Failing it would
        // discard a result the provider is already billing for.
        await markFailed(tenantId, jobId, FAILURE, { onlyIfLeaseExpired: true });
    } catch (error) {
        if (
            error instanceof JobTransitionError &&
            (error.reason === 'already_terminal' || error.reason === 'missing')
        ) {
            // Finished, or gone, between the read and the write: nothing left to do.
            logger.info('Dead-lettered job no longer needs finalising', {
                jobId,
                reason: error.reason,
            });
            return;
        }
        // `leased` and faults are retried: a held lease expires by the clock, after
        // which the redelivered message either finds the job terminal or closes it.
        // Reported per message, so the rest of the batch is not retried.
        throw error;
    }

    const identity: JobIdentity = {
        tenantId,
        jobId,
        invocationType: payload.invocationType,
        logicalModelId: payload.logicalModelId,
        provider: payload.provider,
        providerModelId: payload.providerModelId,
        region: payload.region,
        aliasId: payload.aliasId ?? null,
        routeIndex: payload.routeIndex ?? null,
    };

    await announceJobFailure(identity, {
        httpStatus: 500,
        code: FAILURE.code,
        message: FAILURE.message,
        retryable: true,
        recognised: true,
    });

    metrics.addMetric('AsyncJobWorkerFailures', MetricUnit.Count, 1);
}

/**
 * Partial batch response: only the messages that failed are returned to the queue.
 *
 * Throwing for one record used to fail the whole batch of up to ten, so records
 * already finalised were redelivered with it and re-announced their terminal
 * events. Requires `ReportBatchItemFailures` on the event source mapping.
 */
const lambdaHandler = async (event: SQSEvent): Promise<SQSBatchResponse> => {
    const batchItemFailures: SQSBatchResponse['batchItemFailures'] = [];
    for (const record of event.Records) {
        try {
            await finaliseRecord(record);
        } catch (error) {
            logger.error('Failed to finalise dead-lettered job; leaving the message for retry', {
                messageId: record.messageId,
                error: error instanceof Error ? error.message : String(error),
            });
            batchItemFailures.push({ itemIdentifier: record.messageId });
        }
    }
    return { batchItemFailures };
};

export const handler = middy(lambdaHandler).use(
    backgroundMiddleware({ logger, tracer, metrics }),
);
