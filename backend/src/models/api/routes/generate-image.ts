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
import { executionSourceFrom, onBehalfOfFrom, readCallerAttribution } from './invoke.js';
import {
    assetIdsOf,
    compileGenerationPrompt,
    mediaForPurpose,
} from '../../application/generation-prompt.js';

import { permissionGranted } from '../../domain/authorization.js';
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

    // Turning the provider's safety checker off is a separate capability. The
    // worker reads the decision off the stored request and passes it to a provider
    // that has the knob (fal `enable_safety_checker`); it is recorded with the job.
    const safetyOff = request.metadata?.safetyChecker === false;
    if (safetyOff && !permissionGranted(ctx.permissions ?? [], 'models:disable_safety')) {
        return errorResponse(
            403,
            'SAFETY_CHECKER_REQUIRED',
            "Turning the safety checker off needs the 'models:disable_safety' permission.",
        );
    }

    // A prompt reference is compiled NOW and flattened into the worker's
    // plain `input` — the text as `input.prompt`, the `source` media part as the
    // image-to-image input, every asset it named as provenance. A bad reference or
    // variable is a 4xx here rather than a job that fails minutes later.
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
        const source = request.input.image ?? mediaForPurpose(compiled.media, 'source');
        const sourceAssetIds = [...new Set([...(request.input.sourceAssetIds ?? []), ...assetIdsOf(compiled.media)])];
        input = {
            ...input,
            prompt: compiled.text,
            ...(source ? { image: source } : {}),
            ...(sourceAssetIds.length ? { sourceAssetIds } : {}),
        };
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
        invocationType: 'image_generation',
        ...caller,
        model: request.model,
        requestPayload: {
            ...input,
            ...(safetyOff ? { safetyChecker: false } : {}),
            ...promptAttribution,
        },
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
