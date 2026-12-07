/**
 * Announcing that an async job has finished.
 *
 * TWO events per terminal outcome, and they are not interchangeable:
 *
 * * `ModelInvoked` / `ModelInvocationFailed` are BILLING facts. The cost
 *   aggregator rolls them into monthly and daily aggregates.
 * * `ModelJobCompleted` is a CONTROL fact. The pipelines async-job router turns
 *   it into `SendTaskSuccess` / `SendTaskFailure` against the Step Functions
 *   execution parked on `wait-for-async-job`.
 *
 * Overloading either one breaks a consumer. `ModelInvoked` is also emitted for
 * synchronous calls, which never paused anything, so routing it to the pipelines
 * router would resume executions that were never waiting; and `ModelJobCompleted`
 * carries no usage or cost, so billing cannot be derived from it.
 *
 * Neither event carries the job's OUTPUT. EventBridge caps a detail at 256 KB and
 * a model response can exceed that, so the events carry `statusUrl` and the
 * consumer fetches the result. An event that sometimes fails to publish because
 * the answer was too long is worse than useless — it fails exactly on the large
 * jobs whose completion matters most.
 *
 * All publishing here is best-effort. The job's terminal state is already durable
 * in DynamoDB before any of this runs, and the pipelines stale-job sweeper is the
 * backstop for a lost control event.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { generationSnapshot } from '../domain/provenance.js';
import {
    EVENT_SOURCE,
    SCHEMA_VERSION,
    type CallerAttribution,
    type InvocationType,
} from '../domain/events.js';
import type { UsageQuantities } from '../domain/models.js';
import { getProviderModel } from '../infra/catalog-repository.js';
import { publishEvent } from '../infra/event-publisher.js';
import type { ErrorOutcome } from './error-outcome.js';
import { publishInvocationFailed } from './invocation-events.js';

const logger = new Logger({ serviceName: 'models-job-lifecycle' });

/** Identity of the job, as every terminal event needs it. */
export interface JobIdentity {
    tenantId: string;
    jobId: string;
    invocationType: InvocationType;
    logicalModelId: string;
    provider: string;
    providerModelId: string;
    region: string;
    aliasId: string | null;
    routeIndex: number | null;
}

/**
 * Publish the control event that resumes a paused pipeline execution.
 *
 * `detail` keys are snake_case because the router's correlation paths read
 * `detail.job_id`, `detail.status` and `detail.tenant_id` — the platform-wide
 * event-detail convention.
 */
export async function publishJobCompleted(
    job: JobIdentity,
    status: 'completed' | 'failed',
    error?: { code: string; message: string },
): Promise<void> {
    try {
        await publishEvent({
            source: EVENT_SOURCE,
            detailType: 'ModelJobCompleted',
            schemaVersion: SCHEMA_VERSION,
            tenantId: job.tenantId,
            timestamp: new Date().toISOString(),
            job_id: job.jobId,
            tenant_id: job.tenantId,
            status,
            invocationType: job.invocationType,
            logicalModelId: job.logicalModelId,
            provider: job.provider,
            providerModelId: job.providerModelId,
            // Where the caller fetches the answer. Deliberately a pointer: the
            // result itself can exceed EventBridge's detail limit.
            statusUrl: `/v1/models/jobs/${job.jobId}`,
            ...(error ? { error } : {}),
        });
    } catch (err) {
        logger.error('Failed to publish ModelJobCompleted event', {
            jobId: job.jobId,
            error: String(err),
        });
    }
}

/**
 * Announce a job that failed.
 *
 * Publishes the billing fact and the control fact together. A paused execution
 * needs the second one or it waits out its whole task timeout on a job already
 * known to have failed.
 */
export async function announceJobFailure(
    job: JobIdentity,
    outcome: ErrorOutcome,
    caller?: CallerAttribution,
): Promise<void> {
    await Promise.allSettled([
        publishInvocationFailed({
            tenantId: job.tenantId,
            // The job id IS the invocation id for a queued invocation: one job runs
            // one invocation, and sharing the id is what lets a cost record be
            // traced back to the job that caused it.
            invocationId: job.jobId,
            logicalModelId: job.logicalModelId,
            aliasId: job.aliasId,
            outcome,
        }),
        publishJobCompleted(job, 'failed', { code: outcome.code, message: outcome.message }),
    ]);
    void caller;
}

/**
 * Announce a job that succeeded.
 *
 * `ModelInvoked` is published by the invocation pipeline itself when the job ran
 * one (it owns the usage and cost figures), so `publishInvoked` is false for
 * those to avoid a duplicate billing fact. Job types that do not run through that
 * pipeline publish it here — WITH the caller recorded at submission, or a
 * downstream consumer keyed on `callerContext.executionId` (the Pipelines
 * model-cost ledger) would see every asynchronous job as unattributed spend.
 */
export async function announceJobSuccess(
    job: JobIdentity,
    opts: {
        publishInvoked: boolean;
        usage?: UsageQuantities;
        cost?: { totalCost: number | null; currency: string };
        latencyMs?: number;
        caller?: CallerAttribution;
    },
): Promise<void> {
    const publishes: Promise<unknown>[] = [publishJobCompleted(job, 'completed')];

    if (opts.publishInvoked) {
        // The model as the catalog names it NOW — the snapshot is "the name at the
        // time of the call", and without it every generation's ModelInvocation in
        // the graph was labelled ''. Best effort: a catalog miss labels nothing
        // rather than failing the announcement.
        const displayName = await getProviderModel(job.tenantId, job.provider, job.providerModelId)
            .then((m) => m?.modelName ?? '')
            .catch(() => '');
        publishes.push(
            publishEvent({
                source: EVENT_SOURCE,
                detailType: 'ModelInvoked',
                schemaVersion: SCHEMA_VERSION,
                tenantId: job.tenantId,
                timestamp: new Date().toISOString(),
                invocationId: job.jobId,
                // Provenance snapshot. Generation jobs (image/video/audio) run no
                // Prompt Service prompt, so the snapshot is the model alone.
                generation: generationSnapshot({
                    invocationId: job.jobId,
                    model: {
                        modelId: job.logicalModelId,
                        providerId: job.provider,
                        providerModelId: job.providerModelId,
                        displayName,
                    },
                }),
                logicalModelId: job.logicalModelId,
                provider: job.provider,
                providerModelId: job.providerModelId,
                invocationType: job.invocationType,
                usage: opts.usage ?? { inputTokens: 0, outputTokens: 0 },
                cost: opts.cost ?? { totalCost: null, currency: 'USD' },
                latencyMs: opts.latencyMs ?? 0,
                retryCount: 0,
                aliasId: job.aliasId,
                routeIndex: job.routeIndex,
                region: job.region,
                ...(opts.caller?.sourceService ? { sourceService: opts.caller.sourceService } : {}),
                ...(opts.caller?.callerContext ? { callerContext: opts.caller.callerContext } : {}),
            }).catch((err) =>
                logger.error('Failed to publish ModelInvoked event', { error: String(err) }),
            ),
        );
    }

    await Promise.allSettled(publishes);
}
