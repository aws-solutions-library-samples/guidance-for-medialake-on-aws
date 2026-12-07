/**
 * Async Job Worker — SQS consumer Lambda entry point.
 *
 * Deliberately thin. Everything about a job's lifecycle lives in `run-job.ts`, and
 * what each kind of job actually does lives in `processors/`. This file only turns
 * SQS records into calls.
 *
 * Handles queued `/invoke` invocations (models that are synchronous but slower than
 * API Gateway's 29-second ceiling), image generation, batch inference and
 * asynchronous embedding.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { Tracer } from '@aws-lambda-powertools/tracer';
import middy from '@middy/core';
import type { SQSEvent, Context } from 'aws-lambda';
import { backgroundMiddleware } from '@medialake/utilities';
import type { JobPayload } from '../../infra/sqs-client.js';
import { runJob } from './run-job.js';
import { loadEndUserSalt } from '../../infra/end-user-salt.js';
import { workerMetrics as metrics } from './worker-metrics.js';

const logger = new Logger({ serviceName: 'async-job-worker' });
const tracer = new Tracer({ serviceName: 'async-job-worker' });

/** Fallback when the runtime does not report remaining time (tests). */
const LAMBDA_TIMEOUT_MS = 15 * 60 * 1000;

const lambdaHandler = async (event: SQSEvent, context: Context): Promise<void> => {
    const remainingMs = context.getRemainingTimeInMillis?.() ?? LAMBDA_TIMEOUT_MS;
    await loadEndUserSalt();

    for (const record of event.Records) {
        const payload: JobPayload = JSON.parse(record.body);

        logger.info('Processing async job', {
            jobId: payload.jobId,
            tenantId: payload.tenantId,
            invocationType: payload.invocationType,
        });

        // Not caught here: `runJob` turns a job failure into a terminal state and
        // the events that go with it, so anything still propagating is a failure of
        // the WORKER rather than of the job — a re-queue that did not take, or an
        // infrastructure fault. Those must reach the event source so the message is
        // redelivered instead of being quietly consumed.
        await runJob(payload, remainingMs);
    }
};

export const handler = middy(lambdaHandler).use(
    backgroundMiddleware({ logger, tracer, metrics }),
);
