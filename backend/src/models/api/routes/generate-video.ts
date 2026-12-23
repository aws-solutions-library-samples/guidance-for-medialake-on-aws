/**
 * POST /models/generate/video — async video generation.
 *
 * Transport only: validate, delegate to the shared enqueue path, render 202.
 * Resolution, policy, job creation, de-duplication and the enqueue-failure
 * handling all live in `application/enqueue-job.ts`.
 *
 * `estimatedCompletionSeconds` is the highest of the generate routes because video
 * is: a five-second clip on the cheaper families runs past a minute. It is only a
 * hint to the poller — the job's real deadline comes from `deadlineMsFor`.
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { enqueueJob } from '../../application/enqueue-job.js';
import { principalFrom } from '../../application/run-generation-cap.js';
import { executionSourceFrom, onBehalfOfFrom, readCallerAttribution } from './invoke.js';
import {
    assetIdsOf,
    compileGenerationPrompt,
    mediaForPurpose,
} from '../../application/generation-prompt.js';

import { deriveIdempotencyKey, readIdempotencyKey } from '../../application/idempotency.js';
import { VideoGenerateRequestSchema } from '../models.js';
import { getJob } from '../../infra/invocation-repository.js';
import {
    awaitTerminalJob,
    isTerminal,
    parseWaitSeconds,
    renderJob,
} from '../../application/collect-job.js';

export const generateVideo: RouteHandler = async (event, ctx, _params) => {
    const body = event.body ? JSON.parse(event.body) : {};
    const parsed = VideoGenerateRequestSchema.safeParse(body);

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

    // A prompt reference is compiled NOW and flattened into the worker's
    // plain `input` — the text as `input.prompt`, the `first_frame` (or `source`)
    // media part as the first frame, every asset it named as provenance.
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
        const firstFrame =
            request.input.image ??
            (request.input.imageUrl ? undefined : mediaForPurpose(compiled.media, 'first_frame', 'source'));
        const sourceAssetIds = [...new Set([...(request.input.sourceAssetIds ?? []), ...assetIdsOf(compiled.media)])];
        input = {
            ...input,
            prompt: compiled.text,
            ...(firstFrame ? { image: firstFrame } : {}),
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
        invocationType: 'video_generation',
        ...caller,
        // The signed caller: a pipeline-node call is held to the per-run generation cap.
        principal: principalFrom(ctx.rawClaims),
        model: request.model,
        requestPayload: { ...input, ...promptAttribution },
        idempotencyKey:
            readIdempotencyKey(event.headers) ??
            deriveIdempotencyKey({
                tenantId: ctx.tenantId,
                invocationType: 'video_generation',
                ...caller,
                body,
            }),
        estimatedCompletionSeconds: 120,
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
