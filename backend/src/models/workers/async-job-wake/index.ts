/**
 * Wake a queued provider job when the provider says it is done.
 *
 * A fal media job is submitted to fal's queue with a single-use, fal-signed callback
 * URL from the webhooks service. When fal POSTs the result there, the webhooks ingress
 * verifies it and publishes `WebhookReceived` (kind `callback`, event_source
 * `media-lake.models`); EventBridge routes it here through SQS.
 *
 * All this does is put the job back on the work queue NOW instead of at its next
 * backstop poll. It never trusts the callback's content: the worker re-polls fal with
 * the tenant's own key and reads the result from fal, so a forged or replayed
 * notification can at worst cause one early poll.
 *
 * Trust: `tenant_id` and `job_id` are taken from the callback ENDPOINT record (the
 * webhooks domain stamps them), not from the provider's body.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { Tracer } from '@aws-lambda-powertools/tracer';
import { Metrics, MetricUnit } from '@aws-lambda-powertools/metrics';
import { MODELS_METRICS_NAMESPACE } from '../../infra/metrics.js';
import middy from '@middy/core';
import type { SQSBatchResponse, SQSEvent } from 'aws-lambda';
import { backgroundMiddleware } from '@medialake/utilities';
import { getJob } from '../../infra/invocation-repository.js';
import type { JobPayload } from '../../infra/sqs-client.js';
import { currentPollGeneration, redriveJob } from '../../application/job-redrive.js';
import { MODELS_CALLBACK_SOURCE } from '../../infra/webhook-callbacks.js';

const logger = new Logger({ serviceName: 'models-async-job-wake' });
const tracer = new Tracer({ serviceName: 'models-async-job-wake' });
const metrics = new Metrics({
    namespace: MODELS_METRICS_NAMESPACE,
    serviceName: 'models-async-job-wake',
});

interface WebhookReceivedDetail {
    tenant_id?: string;
    kind?: string;
    event_source?: string;
    job_id?: string;
    delivery_id?: string;
    /** fal: the request id its signature covers. */
    sender_delivery_id?: string;
    /**
     * Mapped body fields; `request_id` when the provider sent one (fal, Higgsfield), or
     * AudioShake's task `id`, which the webhooks service maps to it.
     */
    fields?: Record<string, unknown>;
}

export type WakeOutcome =
    | 'woken'
    | 'ignored:not_models_callback'
    | 'ignored:unknown_job'
    | 'ignored:terminal'
    | 'ignored:no_wake_payload'
    | 'ignored:request_mismatch';

/** Decide and act for one event. Exported for tests. */
export async function wake(event: {
    source?: string;
    'detail-type'?: string;
    detail?: WebhookReceivedDetail;
}): Promise<WakeOutcome> {
    const detail = event.detail ?? {};
    if (
        event.source !== 'media-lake.webhooks' ||
        detail.kind !== 'callback' ||
        detail.event_source !== MODELS_CALLBACK_SOURCE ||
        !detail.tenant_id ||
        !detail.job_id
    ) {
        return 'ignored:not_models_callback';
    }
    const job = await getJob(detail.tenant_id, detail.job_id);
    if (!job) return 'ignored:unknown_job';
    if (job.status !== 'queued' && job.status !== 'processing') return 'ignored:terminal';

    // The re-drive message the worker stored when it attached the callback. Its
    // tenant/job must be the record's own — a stored payload naming another job is a
    // corrupted record, not something to act on.
    const handle = (job.providerInvocations ?? []).find((h) => h.wake && h.status === 'InProgress');
    const wakePayload = handle?.wake as JobPayload | undefined;
    if (!wakePayload || wakePayload.jobId !== job.jobId || wakePayload.tenantId !== job.tenantId) {
        return 'ignored:no_wake_payload';
    }
    // The callback names the provider request it is about. A URL-only callback
    // (Higgsfield and AudioShake cannot sign) could in principle be POSTed by anyone
    // holding the URL; a request id that is not this job's request makes it a no-op
    // instead of an early poll. Absent id → nothing to compare, wake as before (the
    // worker re-polls the provider and never trusts the body either way).
    const claimed =
        typeof detail.fields?.request_id === 'string'
            ? detail.fields.request_id
            : detail.sender_delivery_id;
    if (claimed && handle?.invocationArn && claimed !== handle.invocationArn) {
        return 'ignored:request_mismatch';
    }
    // One generation above anything known, so the delayed backstop the worker
    // left behind is superseded and dropped at pickup instead of polling again.
    // Sent before the bump: a lost bump leaves both messages valid.
    const { generation } = await redriveJob(
        wakePayload,
        currentPollGeneration(job, wakePayload),
        0,
    );
    logger.info('Woke a provider job from its callback', {
        jobId: job.jobId,
        tenantId: job.tenantId,
        deliveryId: detail.delivery_id,
        pollGeneration: generation,
    });
    return 'woken';
}

const lambdaHandler = async (event: SQSEvent): Promise<SQSBatchResponse> => {
    const failures: SQSBatchResponse['batchItemFailures'] = [];
    for (const record of event.Records) {
        try {
            const outcome = await wake(JSON.parse(record.body));
            metrics.addMetric(
                outcome === 'woken' ? 'ProviderJobsWoken' : 'ProviderWakeIgnored',
                MetricUnit.Count,
                1,
            );
            if (outcome !== 'woken') logger.info('Wake ignored', { outcome });
        } catch (error) {
            logger.error('Wake failed; leaving the message for redelivery', {
                messageId: record.messageId,
                error: String(error),
            });
            failures.push({ itemIdentifier: record.messageId });
        }
    }
    return { batchItemFailures: failures };
};

export const handler = middy(lambdaHandler).use(backgroundMiddleware({ logger, tracer, metrics }));
