/**
 * POST /models/generate/audio — async audio generation.
 *
 * Transport only: validate, delegate to the shared enqueue path, render 202.
 * Resolution, policy, job creation, de-duplication and the enqueue-failure
 * handling all live in `application/enqueue-job.ts`, shared with `/generate/image`,
 * `/batch`, `/embed` and the async branch of `/invoke`.
 *
 * Async rather than synchronous for the same reason image generation is: the
 * provider holds the connection until the endpoint finishes, and that outlives an
 * API Gateway integration timeout.
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { enqueueJob } from '../../application/enqueue-job.js';
import { readCallerAttribution } from './invoke.js';
import { deriveIdempotencyKey, readIdempotencyKey } from '../../application/idempotency.js';
import { AudioGenerateRequestSchema } from '../models.js';
import { getJob } from '../../infra/invocation-repository.js';
import {
    awaitTerminalJob,
    isTerminal,
    parseWaitSeconds,
    renderJob,
} from '../../application/collect-job.js';

export const generateAudio: RouteHandler = async (event, ctx, _params) => {
    const body = event.body ? JSON.parse(event.body) : {};
    const parsed = AudioGenerateRequestSchema.safeParse(body);

    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),
            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid request body', undefined, details);
    }

    const request = parsed.data;

    // Who is submitting, carried onto the job so the ledger row the worker

    // writes minutes later names them instead of "Unattributed".

    const caller = readCallerAttribution(event.headers, body);


    const result = await enqueueJob({
        ctx: {
            tenantId: ctx.tenantId,
            userId: ctx.userId,
            correlationId: ctx.correlationId,
        },
        userId: ctx.userId,
        invocationType: 'audio_generation',
        ...caller,
        model: request.model,
        requestPayload: request.input as unknown as Record<string, unknown>,
        idempotencyKey:
            readIdempotencyKey(event.headers) ??
            deriveIdempotencyKey({
                tenantId: ctx.tenantId,
                invocationType: 'audio_generation',
                ...caller,
                body,
            }),
        estimatedCompletionSeconds: 45,
    });

    // Answer with the finished job when the caller asked to wait. Generation
    // stays asynchronous; this spends only the caller's own request time, and a
    // model that outruns the budget still yields the 202 and a job id. See
    // application/collect-job.ts for why a caller that cannot sleep needs this.
    const waitSeconds = parseWaitSeconds(request.waitSeconds);
    if (waitSeconds > 0) {
        const found = await getJob(ctx.tenantId, result.jobId);
        if (found) {
            const job = await awaitTerminalJob(ctx.tenantId, result.jobId, waitSeconds, found);
            if (isTerminal(job)) {
                return jsonResponse(await renderJob(job));
            }
        }
    }

    return jsonResponse(
        {
            jobId: result.jobId,
            status: result.status,
            statusUrl: result.statusUrl,
            estimatedCompletionSeconds: result.estimatedCompletionSeconds,
        },
        202,
    );
};
