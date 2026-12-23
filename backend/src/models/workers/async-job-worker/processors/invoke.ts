/**
 * Running a queued `/invoke` job.
 *
 * Calls `executeInvocation` — the SAME function the synchronous route calls, not a
 * copy of it. That is the entire point of the extraction: a queued invocation must
 * resolve, apply policy, compile its prompt, run its capability gates, enforce its
 * output contract and record its cost identically to an inline one. Two
 * implementations would drift, and the drift would be invisible until a cost
 * report or an enforcement audit disagreed with itself.
 *
 * The request was validated at submission and stored on the job record, along with
 * the caller attribution read from HTTP headers the worker will never see.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import {
    executeInvocation,
    type InvocationSuccess,
} from '../../../application/execute-invocation.js';
import type { InvokeRequest } from '../../../api/models.js';
import type { CallerAttribution } from '../../../domain/events.js';
import type { RequestContext as DomainRequestContext } from '../../../domain/models.js';
import type { HydratedJobPayload } from '../../../infra/sqs-client.js';

const logger = new Logger({ serviceName: 'invoke-processor' });

/** What the enqueue path stored for the worker to run. */
interface StoredInvokeRequest {
    request: InvokeRequest;
    caller?: CallerAttribution;
    /** The person to forward on the compile and why the model runs. */
    context?: Pick<DomainRequestContext, 'onBehalfOf' | 'executionSource'>;
}

export async function processInvoke(
    payload: HydratedJobPayload,
    abortSignal?: AbortSignal,
): Promise<InvocationSuccess> {
    const startTime = Date.now();
    const stored = payload.requestPayload as unknown as StoredInvokeRequest;

    if (!stored?.request) {
        // The record exists but does not hold a request. Nothing can run, and
        // guessing a default would invoke a model the caller never asked for.
        throw new Error(
            `Job '${payload.jobId}' has no stored invoke request; cannot execute`,
        );
    }

    logger.info('Executing queued invocation', {
        jobId: payload.jobId,
        mode: stored.request.mode,
        modelId: payload.logicalModelId,
    });

    return executeInvocation({
        request: stored.request,
        ctx: {
            tenantId: payload.tenantId,
            userId: payload.userId,
            // The job id is the correlation handle once the HTTP request is gone.
            correlationId: payload.jobId,
            ...(stored.context ?? {}),
        },
        // Restored from the record: `X-Source-Service` and `callerContext` were
        // read at submission and are unreachable from here, so without persisting
        // them pipeline and agent spend would be unattributable for every queued
        // invocation.
        caller: stored.caller ?? {},
        invocationId: payload.jobId,
        // Splits queued spend from inline spend in the invocation record.
        mode: 'async',
        // Times the provider call, not the queue wait: the job's own timing map
        // already records how long it sat waiting to be picked up.
        startTime,
        // The worker's budget: the provider call is abandoned before Lambda would kill
        // the worker mid-call (see ProcessorContext.abortSignal).
        ...(abortSignal ? { abortSignal } : {}),
    });
}
