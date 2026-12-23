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
import { principalFrom } from '../../application/run-generation-cap.js';
import { executionSourceFrom, onBehalfOfFrom, readCallerAttribution } from './invoke.js';
import { compileGenerationPrompt } from '../../application/generation-prompt.js';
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

    // A prompt reference is compiled NOW and its text becomes `input.prompt`.
    // Audio takes no media from the prompt: a voice is a library reference, which
    // the destination maps, not a media part.
    let input = request.input as unknown as Record<string, unknown>;
    let promptAttribution: Record<string, unknown> = {};
    if (request.prompt) {
        const compiled = await compileGenerationPrompt({
            prompt: request.prompt,
            media: request.media,
            ctx: {
                tenantId: ctx.tenantId,
                onBehalfOf: onBehalfOfFrom(ctx),
                executionSource: executionSourceFrom(caller, request.metadata),
            },
        });
        input = { ...input, prompt: compiled.text };
        promptAttribution = {
            promptAttribution: compiled.attribution,
            ...(Object.keys(compiled.settings).length ? { promptSettings: compiled.settings } : {}),
            // The parts the route did not place; the worker maps them per provider.
            ...(compiled.media.length ? { promptMedia: compiled.media } : {}),
        };
    }

    const result = await enqueueJob({
        ctx: {
            tenantId: ctx.tenantId,
            userId: ctx.userId,
            correlationId: ctx.correlationId,
            onBehalfOf: onBehalfOfFrom(ctx),
        },
        userId: ctx.userId,
        invocationType: 'audio_generation',
        ...caller,
        // The signed caller: a pipeline-node call is held to the per-run generation cap.
        principal: principalFrom(ctx.rawClaims),
        model: request.model,
        requestPayload: { ...input, ...promptAttribution },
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
