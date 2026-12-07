/**
 * POST /models/decide — calibrated answers to typed questions about a state (+ images).
 *
 * The Strands Decider's contract: a text `state`, up to four `images` (S3 references to
 * frames), and named `questions` of three kinds — `noul` (yes/no), `choice` (one of N
 * options) and `score` (an ordered scale). It answers with a PROBABILITY DISTRIBUTION per
 * question, a calibrated `confidence`, and (per kind) the chosen option, P(true) or the
 * expected level. The video content-routing classifier calls this per frame batch.
 *
 * ## Not a chat mode
 *
 * The response is probabilities over options the CALLER named in the request, read by a
 * pointer head — not generated text parsed into a label. That is why this is a route rather
 * than an `/invoke` mode: there is no completion to wrap, and a chat model handed this body
 * would answer in prose, so the capability is asserted, not inferred (422, as `/rerank`).
 *
 * ## The tenant boundary on images
 *
 * The route authorizes the caller for `models:invoke`; the inference FUNCTION'S role holds
 * the `s3:GetObject`. The caller never reads a frame. So, as for `/embed` media, "which
 * frames may be scored" must be bounded here: every image reference must sit in the
 * derived or pipeline bucket under the caller's tenant prefix, and the same prefixes are
 * passed to the function, which refuses anything outside them before touching S3. Two
 * checks that agree, so neither is a formality.
 *
 * ## Synchronous, with a budget
 *
 * The Decider on CPU answers a 4-frame, 5-question request in ~30 s — over API
 * Gateway's 29 s. This route is therefore for SHORT requests (text, one or two questions,
 * ~5 s); the pipeline nodes call the Decider through the Models Service's async job path.
 * A request that would exceed the budget is still accepted here — the caller chose the
 * shape — but the timeout is surfaced as 504 with the shape named, not as a generic 502.
 *
 * ## Cost
 *
 * Recorded as `requests` plus `computeSeconds`: an internal Lambda model has no token price;
 * `calculateCost` yields `cost: null` for internal models, and the compute time is what a
 * later rate card would price.
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse, newId } from '@medialake/utilities';
import { readCallerAttribution } from './invoke.js';
import { Logger } from '@aws-lambda-powertools/logger';
import { DecideRequestSchema } from '../models.js';
import {
    resolveModelReference,
    coerceModelReference,
    modelReferenceLabel,
    NotFoundError,
    AllRoutesFailedError,
} from '../../domain/catalog-resolver.js';
import { validateModelPolicy, ForbiddenError } from '../../domain/policy-checker.js';
import { calculateCost } from '../../domain/cost-calculator.js';
import { parseS3Reference } from '../../domain/media-embedding.js';
import {
    invokeInternalFunction,
    type InternalDecideRequest,
    type InternalDecideResponse,
} from '../../infra/internal-lambda.js';
import { getModelPolicy } from '../../infra/catalog-repository.js';
import { writeInvocationRecord } from '../../infra/invocation-repository.js';
import { publishEvent } from '../../infra/event-publisher.js';
import { EVENT_SOURCE, SCHEMA_VERSION } from '../../domain/events.js';
import type { RequestContext as DomainRequestContext } from '../../domain/models.js';

const logger = new Logger({ serviceName: 'models-decide' });

/** The buckets frames may be read from. Both are tenant-prefixed (`tenant/{id}/…`). */
const DERIVED_BUCKET = process.env.DERIVED_BUCKET ?? '';
const PIPELINE_BUCKET = process.env.PIPELINE_BUCKET ?? '';

/**
 * The S3 prefixes a tenant's frames may live under. The derived bucket keys every
 * representation as `tenant/{tenantId}/assets/...`; the pipeline bucket keys execution
 * artefacts as `tenants/{tenantId}/...` (note the plural — two services, two conventions,
 * both tenant-first, which is what makes a prefix check sufficient).
 */
export function allowedImagePrefixes(tenantId: string): string[] {
    const prefixes: string[] = [];
    if (DERIVED_BUCKET) prefixes.push(`s3://${DERIVED_BUCKET}/tenant/${tenantId}/`);
    if (PIPELINE_BUCKET) prefixes.push(`s3://${PIPELINE_BUCKET}/tenants/${tenantId}/`);
    return prefixes;
}

export class ImageReferenceNotAllowedError extends Error {
    readonly code = 'IMAGE_REFERENCE_NOT_ALLOWED';
    constructor(reference: string) {
        super(
            `Image reference '${reference}' is not under the caller's tenant prefix in the ` +
                `derived or pipeline bucket. Frames are read under the inference function's ` +
                `own role, which is scoped to those prefixes; stage the frame there first.`,
        );
        this.name = 'ImageReferenceNotAllowedError';
    }
}

export function assertImagesAllowed(images: readonly string[], prefixes: readonly string[]): void {
    for (const reference of images) {
        // Must parse as an object reference AND name an object BEYOND the tenant prefix: a
        // bare prefix (or a "folder" key ending in '/') is not a frame.
        const underPrefix = prefixes.some(
            (p) => reference.startsWith(p) && reference.length > p.length && !reference.endsWith('/'),
        );
        if (parseS3Reference(reference) === null || !underPrefix) {
            throw new ImageReferenceNotAllowedError(reference);
        }
    }
}

export const decide: RouteHandler = async (event, ctx, _params) => {
    const startTime = Date.now();
    const invocationId = newId();

    const body = event.body ? JSON.parse(event.body) : {};
    const caller = readCallerAttribution(event.headers, body);
    const parsed = DecideRequestSchema.safeParse(body);
    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),
            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid request body', undefined, details);
    }

    const request = parsed.data;
    const modelRef = coerceModelReference(request.model);
    const refLabel = modelReferenceLabel(modelRef);
    const domainCtx: DomainRequestContext = {
        tenantId: ctx.tenantId,
        userId: ctx.userId,
        correlationId: ctx.correlationId,
    };
    const images = request.images ?? [];

    try {
        const resolvedModel = await resolveModelReference(modelRef, domainCtx);
        const aliasId = resolvedModel.source?.kind === 'alias' ? resolvedModel.source.aliasId : null;
        const routeIndex =
            resolvedModel.source?.kind === 'alias' ? resolvedModel.source.routeIndex : null;

        if (resolvedModel.status === 'removed') {
            return errorResponse(410, 'MODEL_REMOVED', `Model '${refLabel}' has been removed`);
        }

        const policy = await getModelPolicy(ctx.tenantId);
        validateModelPolicy(policy, resolvedModel);

        if (!resolvedModel.capabilities.includes('decide')) {
            return errorResponse(
                422,
                'CAPABILITY_NOT_DECLARED',
                `Model '${refLabel}' does not declare the 'decide' capability. A decision model ` +
                    `answers with probabilities over the options named in the request, which no ` +
                    `modality pair expresses — the catalog entry must declare it. A chat model ` +
                    `handed this body would answer in prose.`,
            );
        }
        if (resolvedModel.transport !== 'internal-lambda') {
            return errorResponse(
                422,
                'TRANSPORT_NOT_SUPPORTED',
                `Model '${refLabel}' is served over '${resolvedModel.transport ?? 'unknown'}'; ` +
                    `/decide is implemented for internal-lambda decision models only.`,
            );
        }

        const prefixes = allowedImagePrefixes(ctx.tenantId);
        if (images.length > 0 && prefixes.length === 0) {
            return errorResponse(
                503,
                'CONFIGURATION_ERROR',
                'DERIVED_BUCKET / PIPELINE_BUCKET are unset, so image references cannot be ' +
                    'validated. Refusing rather than scoring frames from an unbounded location.',
            );
        }
        assertImagesAllowed(images, prefixes);

        const payload: InternalDecideRequest = {
            state: request.state,
            images,
            questions: request.questions,
            tenantId: ctx.tenantId,
            allowedPrefixes: prefixes,
            modelVersion: resolvedModel.decision?.modelVersion,
        };
        const result = (await invokeInternalFunction(
            resolvedModel.modelId,
            payload,
        )) as InternalDecideResponse;
        const latencyMs = Date.now() - startTime;

        const usage = {
            requests: 1,
            images: result.usage?.images ?? images.length,
            computeSeconds: Math.max(0.001, (result.latencyMs ?? latencyMs) / 1000),
        };
        const cost = calculateCost(resolvedModel, { requests: 1 });

        const response = {
            model: resolvedModel.modelId,
            runtime: result.runtime,
            answers: result.answers,
            usage: { ...usage, tokens: result.usage },
            latencyMs,
            diagnostics: {
                invocationId,
                resolvedModelId: resolvedModel.modelId,
                providerModelId: resolvedModel.providerModelId,
                stageMs: result.stageMs,
                functionLatencyMs: result.latencyMs,
            },
        };

        await Promise.allSettled([
            writeInvocationRecord({
                tenantId: ctx.tenantId,
                invocationId,
                logicalModelId: resolvedModel.modelId,
                provider: resolvedModel.providerId,
                providerModelId: resolvedModel.providerModelId,
                region: resolvedModel.region,
                aliasId,
                routeIndex,
                invocationType: 'decide',
                ...caller,
                mode: 'sync',
                usage: { requests: 1 },
                cost: {
                    totalCost: cost.totalCost,
                    currency: cost.currency,
                    appliedRates: cost.appliedRates,
                    unpricedUnits: cost.unpricedUnits,
                    reason: cost.reason,
                },
                latencyMs,
                retryCount: 0,
                routesTried: [],
                status: 'success',
                errorCode: null,
                executedAt: new Date().toISOString(),
            }).catch((err) => {
                logger.error('Failed to write invocation record', { error: String(err) });
            }),
            publishEvent({
                source: EVENT_SOURCE,
                detailType: 'ModelInvoked',
                schemaVersion: SCHEMA_VERSION,
                tenantId: ctx.tenantId,
                timestamp: new Date().toISOString(),
                invocationId,
                logicalModelId: resolvedModel.modelId,
                provider: resolvedModel.providerId,
                providerModelId: resolvedModel.providerModelId,
                invocationType: 'decide',
                ...caller,
                usage: { requests: 1 },
                cost,
                latencyMs,
                retryCount: 0,
                aliasId,
                routeIndex,
                region: resolvedModel.region,
            }).catch((err) => {
                logger.error('Failed to publish ModelInvoked event', { error: String(err) });
            }),
        ]);

        return jsonResponse(response);
    } catch (error) {
        if (error instanceof NotFoundError) {
            return errorResponse(404, error.code, error.message);
        }
        if (error instanceof AllRoutesFailedError) {
            return errorResponse(503, error.code, error.message);
        }
        if (error instanceof ForbiddenError) {
            return errorResponse(403, error.code, error.message);
        }
        if (error instanceof ImageReferenceNotAllowedError) {
            return errorResponse(403, error.code, error.message);
        }
        const message = String(error);
        // The function distinguishes a caller error (DeciderRequestError: bad question,
        // too many images, options truncated) from a model error; surface the former as 422.
        if (/DeciderRequestError/.test(message)) {
            return errorResponse(422, 'DECIDE_REQUEST_ERROR', message.replace(/^.*DeciderRequestError:\s*/, ''));
        }
        if (/Task timed out|TimeoutError|timed out/i.test(message)) {
            return errorResponse(
                504,
                'DECIDE_TIMEOUT',
                `Decision for model '${refLabel}' exceeded the synchronous budget ` +
                    `(${images.length} image(s), ${Object.keys(request.questions).length} question(s)). ` +
                    `Use fewer images/questions here, or the async job path for frame batches.`,
            );
        }
        logger.error('Decide failed', { error: message, model: refLabel });
        return errorResponse(502, 'PROVIDER_ERROR', `Decision failed for model '${refLabel}': ${message}`);
    }
};
