/**
 * POST /models/generate/image — async image generation.
 *
 * Transport only: validate, delegate to the shared enqueue path, render 202.
 * Resolution, policy, job creation, de-duplication and the enqueue-failure
 * handling all live in `application/enqueue-job.ts`, which this shares with
 * `/batch`, `/embed` and the async branch of `/invoke` — they were four copies of
 * the same sequence, and the copies had already drifted.
 *
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { enqueueJob } from '../../application/enqueue-job.js';
import { readCallerAttribution } from './invoke.js';
import {
    deriveIdempotencyKey,
    readIdempotencyKey,
} from '../../application/idempotency.js';
import { ImageGenerateRequestSchema } from '../models.js';
import { getJob } from '../../infra/invocation-repository.js';
import {
    awaitTerminalJob,
    isTerminal,
    parseWaitSeconds,
    renderJob,
} from '../../application/collect-job.js';

export const generateImage: RouteHandler = async (event, ctx, _params) => {
    const body = event.body ? JSON.parse(event.body) : {};
    const parsed = ImageGenerateRequestSchema.safeParse(body);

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
        invocationType: 'image_generation',
        ...caller,
        model: request.model,
        requestPayload: request.input as unknown as Record<string, unknown>,
        idempotencyKey:
            readIdempotencyKey(event.headers) ??
            deriveIdempotencyKey({
                tenantId: ctx.tenantId,
                invocationType: 'image_generation',
                ...caller,
                body,
            }),
        estimatedCompletionSeconds: 30,
    });

    // Answer with the finished job when the caller asked to wait for it.
    //
    // Generation is genuinely asynchronous and stays that way — this only spends
    // the caller's own request time watching for the result. It exists because a
    // caller that cannot sleep, an LLM agent, otherwise has to submit and then
    // collect, and collecting is a second tool call it has no way to delay. One
    // round trip removes that whole class of failure.
    //
    // Falls through to the 202 when the budget runs out, so a slow model still
    // yields a job id to collect later rather than an error.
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
