/**
 * POST /models/embed — embedding generation, synchronous or asynchronous.
 *
 * The response shape depends on how the resolved model can be invoked:
 *
 *   200 → `{embeddings, provider, usage, diagnostics}` — computed inline.
 *   202 → `{jobId, status, statusUrl}` — queued; poll `GET /v1/models/jobs/{jobId}`.
 *
 * A caller does not choose between them by guessing. `async: true` always takes
 * the job path; `async: false` (the default) takes the inline path unless the
 * model has no synchronous entry point at all, in which case the request is
 * rejected with `409 ASYNC_REQUIRED` rather than quietly answering with a
 * different shape than the caller is parsing. TwelveLabs Marengo Embed 2.7 / 3.0
 * are async-only — they implement no `InvokeModel` — and they are the only models
 * that embed video and audio, so this is the normal path for media, not an edge
 * case.
 *
 * Inline embedding covers **text only**. There is no synchronous multimodal
 * embedding path: the one async-only family is also the only multimodal one, so a
 * sync image/video/audio request is rejected at the boundary by
 * `assertCanEmbed` / `assertModeIsPossible` instead of failing deep inside a
 * provider SDK.
 *
 * Order preservation: `response.embeddings` follows `request.input.items`, with
 * one documented relaxation — a clip model (video/audio) contributes several
 * consecutive entries for the same item id, each carrying its own
 * `metadata.startMs`/`endMs`. See `domain/embed-normalizer.ts`.
 *
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse, newId } from '@medialake/utilities';
import { readCallerAttribution } from './invoke.js';
import { Logger } from '@aws-lambda-powertools/logger';
import { embedMany } from 'ai';
import { EmbedRequestSchema } from '../models.js';
import {
    resolveModelReference,
    coerceModelReference,
    modelReferenceLabel,
    NotFoundError,
    AllRoutesFailedError,
} from '../../domain/catalog-resolver.js';
import { validateModelPolicy, ForbiddenError } from '../../domain/policy-checker.js';
import { calculateCost } from '../../domain/cost-calculator.js';
import {
    assertCanEmbed,
    assertItemsHaveContent,
    assertModeIsPossible,
    assertSyncModalities,
    assertBatchWithinCap,
    assertModelVersion,
    aiSdkEmbedDimensionRefusal,
    decideExecutionMode,
    textOf,
    AsyncRequiredError,
    BatchTooLargeError,
    assertNativeTextBatchWithinCap,
    InvalidEmbedItemError,
    ModelVersionMismatchError,
    NotEmbeddableError,
    SyncModalityUnsupportedError,
} from '../../domain/embed-routing.js';
import { MediaReferenceNotAllowedError } from '../../domain/media-embedding.js';
import { embedMediaInline } from './embed-media.js';
import {
    invokeInternalEmbed,
    InternalLambdaNotConfiguredError,
    InternalLambdaRequestError,
    InternalLambdaTimeoutError,
} from '../../infra/internal-lambda.js';
import { fromDenseVectors, resolveDimension, EmbeddingShapeError } from '../../domain/embed-normalizer.js';
import { toAiSdkEmbeddingModel } from '../../infra/provider-adapters.js';
import { nativeEmbedFamily } from '../../domain/bedrock-families.js';
import { nativeEmbedText } from '../../infra/bedrock-native.js';
import { embedSyncWithTwelveLabs } from '../../infra/twelvelabs-embed.js';
import { TwelveLabsApiError } from '../../infra/twelvelabs-client.js';
import { resolveKeyedProviderCredentials } from '../../application/provider-credentials.js';
import { InvocationInputError, MissingCredentialsError } from '../../application/errors.js';
import { getModelPolicy } from '../../infra/catalog-repository.js';
import { writeInvocationRecord } from '../../infra/invocation-repository.js';
import { generationSnapshot } from '../../domain/provenance.js';
import { enqueueJob } from '../../application/enqueue-job.js';
import {
    deriveIdempotencyKey,
    readIdempotencyKey,
} from '../../application/idempotency.js';
import { publishEvent } from '../../infra/event-publisher.js';
import { EVENT_SOURCE, SCHEMA_VERSION } from '../../domain/events.js';
import type { RequestContext as DomainRequestContext } from '../../domain/models.js';

const logger = new Logger({ serviceName: 'models-embed' });

/** In-flight TwelveLabs requests per synchronous embed call. */
export const TWELVELABS_SYNC_EMBED_CONCURRENCY = 4;

/**
 * In-flight native Bedrock `InvokeModel` calls per synchronous text embed.
 *
 * Native embedding is one input per call, so an unbounded `Promise.all` sent every
 * item at once and a large batch met Bedrock throttling as a burst. Same bound as
 * the TwelveLabs path.
 */
export const NATIVE_SYNC_EMBED_CONCURRENCY = 4;

/** `Promise.all` over `values` with at most `limit` calls in flight, results in input order. */
async function mapBounded<T, R>(
    values: readonly T[],
    limit: number,
    fn: (value: T) => Promise<R>,
): Promise<R[]> {
    const results: R[] = new Array(values.length);
    let next = 0;
    const worker = async () => {
        while (next < values.length) {
            const index = next++;
            results[index] = await fn(values[index]);
        }
    };
    await Promise.all(Array.from({ length: Math.min(limit, values.length) }, worker));
    return results;
}

export const embed: RouteHandler = async (event, ctx, _params) => {
    const startTime = Date.now();
    const invocationId = newId();

    // Validate request body
    const body = event.body ? JSON.parse(event.body) : {};
    // Who is calling, so this invocation appears in the by-caller spend view
    // instead of under "Unattributed". This route wrote its ledger row without a
    // caller, so even a client that DID send X-Source-Service was reported as
    // anonymous.
    const caller = readCallerAttribution(event.headers, body);
    const parsed = EmbedRequestSchema.safeParse(body);

    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),
            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid request body', undefined, details);
    }

    const request = parsed.data;
    const items = request.input.items;
    const modelRef = coerceModelReference(request.model);
    const refLabel = modelReferenceLabel(modelRef);
    const domainCtx: DomainRequestContext = {
        tenantId: ctx.tenantId,
        userId: ctx.userId,
        correlationId: ctx.correlationId,
    };

    try {
        // Resolve target
        const resolvedModel = await resolveModelReference(modelRef, domainCtx);
        const aliasId = resolvedModel.source?.kind === 'alias' ? resolvedModel.source.aliasId : null;
        const routeIndex =
            resolvedModel.source?.kind === 'alias' ? resolvedModel.source.routeIndex : null;

        // Check model status
        if (resolvedModel.status === 'removed') {
            return errorResponse(410, 'MODEL_REMOVED', `Model '${refLabel}' has been removed`);
        }

        if (resolvedModel.status === 'deprecated') {
            logger.warn('Embedding with deprecated model', {
                modelId: resolvedModel.modelId,
                deprecation: resolvedModel.deprecation,
            });
        }

        // Check model policy
        const policy = await getModelPolicy(ctx.tenantId);
        validateModelPolicy(policy, resolvedModel);

        // Boundary checks — capability, modality, mode, item content.
        // All four run before any provider call or job record so a malformed
        // request costs nothing and names its own defect.
        assertCanEmbed(resolvedModel, items, refLabel);
        assertItemsHaveContent(items);
        assertModeIsPossible(resolvedModel, request.async, refLabel, items);
        // Both of these are media-embedding contract terms and both no-op on a text
        // model: the cap is only enforced when the catalog publishes one, and the
        // version check only when the caller pinned one. Run here, with the other
        // boundary checks, so a rejected request costs no inference — the batch cap
        // in particular exists to stop a call that would spend its whole budget
        // before failing.
        assertBatchWithinCap(resolvedModel, items);
        assertModelVersion(resolvedModel, request.options?.modelVersion);

        const mode = decideExecutionMode(resolvedModel, request.async, items);

        // ── Asynchronous path ─────────────────────────────────────────
        if (mode === 'async') {
            // Shared with /invoke, /batch and /generate/image. This route used to
            // be the only one of the four that handled an enqueue failure by
            // marking the job failed — the others answered 202 for a job nothing
            // would process. That handling now applies to all of them.
            const result = await enqueueJob({
                ctx: domainCtx,
                userId: ctx.userId,
                invocationType: 'embedding',
                ...caller,
                model: request.model,
                requestPayload: {
                    items,
                    options: request.options ?? {},
                    metadata: request.metadata ?? {},
                },
                idempotencyKey:
                    readIdempotencyKey(event.headers) ??
                    deriveIdempotencyKey({
                        tenantId: ctx.tenantId,
                        invocationType: 'embedding',
                        ...caller,
                        body,
                    }),
                // Media embedding is minutes, not seconds. A too-low estimate
                // teaches a client to poll uselessly fast.
                estimatedCompletionSeconds: 120,
            });

            logger.info('Embedding job queued', {
                jobId: result.jobId,
                modelId: resolvedModel.modelId,
                itemCount: items.length,
            });

            return jsonResponse(
                {
                    jobId: result.jobId,
                    status: result.status,
                    statusUrl: result.statusUrl,
                    estimatedCompletionSeconds: result.estimatedCompletionSeconds,
                },
                202,
            );
        }

        // ── Synchronous path ──────────────────────────────────────────
        // Text always; `image` additionally on models declaring
        // `media-embedding`. The old check here hard-coded "text only",
        // which was right for a catalog in which every multimodal model was
        // async-only — "not text" and "not servable inline" were the same set. With
        // a synchronous image model in the catalog they come apart, so the gate has
        // to ask the model instead of assuming.
        //
        // Still a boundary check, and still before any provider call: what it
        // prevents is `textOf` returning null for a media item and the provider SDK
        // raising from inside a library the caller never called.
        assertSyncModalities(resolvedModel, items);

        const isMediaEmbedding = resolvedModel.capabilities.includes('media-embedding');
        if (isMediaEmbedding) {
            return await embedMediaInline({
                ctx,
                resolvedModel,
                items,
                options: request.options ?? {},
                invocationId,
                startTime,
                aliasId,
                routeIndex,
            });
        }

        // Every item is text: the guard above rejected the rest, and
        // `assertItemsHaveContent` guaranteed the text is present and non-empty.
        const textValues = items.map((item) => textOf(item) as string);

        // Some Bedrock embedding families the AI SDK cannot express need their
        // native `InvokeModel` body. TwelveLabs Marengo is the one that matters
        // for search: it is async-only for VIDEO/AUDIO but serves a TEXT query
        // synchronously — with a request shape (`{inputType:'text',
        // text:{inputText}}`) the SDK's Titan-shaped embed body does not produce,
        // so the SDK path fails with a Bedrock schema oneOf error. `nativeEmbedText`
        // owns each family's shape; route to it when the model declares one, and
        // fall back to the AI SDK for Titan and the rest.
        //
        // Bedrock native embedding is single-input, so a text batch is embedded
        // item-by-item. That matches how a search query embed calls this (one
        // item); a larger native text batch pays one InvokeModel per item, which is
        // why its size is capped below and its calls are bounded.
        const nativeFamily = nativeEmbedFamily(resolvedModel.providerModelId);
        let denseVectors: number[][];
        let reportedTokens: number | undefined;
        if (resolvedModel.providerId === 'twelvelabs') {
            // TwelveLabs SaaS Marengo: a search query must be embedded by the same
            // model the corpus was, so a text query against a Marengo 3.5 index
            // comes here rather than to a cheaper text encoder. Key-authenticated,
            // so the credential is resolved from the provider's credentialRef.
            const credentials = await resolveKeyedProviderCredentials(ctx.tenantId, 'twelvelabs');
            // Bounded, not one request per item at once: the request schema caps no
            // item count and TwelveLabs rate-limits per API key, so an unbounded
            // fan-out turned one large batch into a burst of 429s against the
            // tenant's whole quota. Order is preserved — vector i is item i.
            const results = await mapBounded(items, TWELVELABS_SYNC_EMBED_CONCURRENCY, (item) =>
                embedSyncWithTwelveLabs({
                    credentials,
                    providerModelId: resolvedModel.providerModelId,
                    item,
                }),
            );
            denseVectors = results.map((r) => r.vector);
            const counted = results.filter((r) => typeof r.inputTokens === 'number');
            reportedTokens =
                counted.length === results.length
                    ? counted.reduce((sum, r) => sum + (r.inputTokens ?? 0), 0)
                    : undefined;
        } else if (nativeFamily) {
            // Before any InvokeModel: a refused request spends nothing.
            assertNativeTextBatchWithinCap(items);
            const nativeResults = await mapBounded(textValues, NATIVE_SYNC_EMBED_CONCURRENCY, (value) =>
                nativeEmbedText(resolvedModel, value),
            );
            denseVectors = nativeResults.map((r, index) => {
                if (!r.vector || r.vector.length === 0) {
                    throw new EmbeddingShapeError(
                        `Native ${nativeFamily} embed returned no vector for item '${items[index].id}'`,
                        r,
                    );
                }
                return r.vector;
            });
            // Native embed does not report a token count; usage stays UNMEASURED
            // rather than fabricated (see the cost note below).
            reportedTokens = undefined;
        } else {
            // The EMBEDDING model, not the chat model: `embedMany` calls
            // `doEmbed()`, which only `EmbeddingModelV1` implements. Passing the
            // chat model here failed inside the SDK with
            // `t.doEmbed is not a function` on every real embedding call.
            //
            // The requested width is forwarded, or refused before any provider
            // call when the model cannot produce it. It used to be dropped: a Titan
            // Text Embeddings V2 request for 512 came back at the default 1024 and
            // the vector store refused it as the wrong width for its index.
            const dimension = request.options?.dimension;
            const dimensionRefusal = aiSdkEmbedDimensionRefusal(resolvedModel, dimension);
            if (dimensionRefusal) throw new InvocationInputError(dimensionRefusal);
            const aiModel = toAiSdkEmbeddingModel(resolvedModel, resolvedModel.credentials);
            // `dimensions` is the SDK's own option: the Bedrock and OpenAI-compatible
            // embedding models each put it in their request body.
            const result = await embedMany({
                model: aiModel,
                values: textValues,
                ...(dimension === undefined ? {} : { dimensions: dimension }),
            });
            denseVectors = (result.embeddings ?? []) as number[][];
            reportedTokens = result.usage?.tokens;
        }

        const latencyMs = Date.now() - startTime;
        const embeddings = fromDenseVectors(items, denseVectors);

        const units = items.length;
        // Text embedding bills per input token, so the provider's token count is
        // the billable quantity. When it does not report one (native embed never
        // does), the quantity is UNMEASURED — it is not the item count.
        // Substituting `units` here (as this did) priced 12 documents as 12 tokens:
        // a per-1k-token rate applied to a number three orders of magnitude too
        // small, which reads as a plausible near-zero cost rather than as the
        // missing measurement it is.
        const usage = typeof reportedTokens === 'number' ? { inputTokens: reportedTokens } : {};
        // Only the input side is declared billable: an embedding model produces no
        // output tokens, so requiring one would report every embed as unknown on a
        // unit it never consumes.
        const cost = calculateCost(resolvedModel, usage, { expected: ['inputTokens'] });

        // Provenance snapshot of what was called; store-embeddings copies it onto the
        // vector set. An embedding has no prompt, so the snapshot is the model alone.
        const generation = generationSnapshot({ invocationId, model: resolvedModel });
        const response = {
            embeddings,
            generation,
            provider: {
                id: resolvedModel.providerId,
                modelId: resolvedModel.providerModelId,
                region: resolvedModel.region,
            },
            usage: {
                units,
                // Null when unknown. Reporting 0 told the caller the job was free.
                estimatedCostUsd: cost.totalCost,
            },
            dimension: resolveDimension(embeddings),
            diagnostics: {
                invocationId,
                latencyMs,
            },
        };

        // Steps 10-11: Persist usage/cost BEFORE returning. Awaited (not
        // fire-and-forget) so the writes complete before Lambda freezes the
        // execution context on return — un-awaited writes race the freeze and
        // silently under-count / lag the usage view. Each .catch keeps a
        // tracking failure from failing the embed response.
        await Promise.allSettled([
            writeInvocationRecord({
                tenantId: ctx.tenantId,
                invocationId,
                generation,
                logicalModelId: resolvedModel.modelId,
                provider: resolvedModel.providerId,
                providerModelId: resolvedModel.providerModelId,
                region: resolvedModel.region,
                aliasId,
                routeIndex,
                invocationType: 'embedding',
                ...caller,
                mode: 'sync',
                // Exactly what was measured. An unreported token count records NO
                // token field rather than a zero, and `cost.reason`
                // (USAGE_UNAVAILABLE) says the amount is unknown — a recorded 0
                // would have read as a measurement and implied a free call.
                usage,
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
                generation,
                logicalModelId: resolvedModel.modelId,
                provider: resolvedModel.providerId,
                providerModelId: resolvedModel.providerModelId,
                invocationType: 'embedding',
                ...caller,
                usage,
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
        if (error instanceof MissingCredentialsError) {
            return errorResponse(422, error.code, error.message);
        }
        if (error instanceof InvocationInputError) {
            // Schema-valid but not servable as asked: an output dimension the model
            // does not offer. 422 VALIDATION_ERROR, as a schema failure answers.
            return errorResponse(error.statusCode, error.code, error.message);
        }
        if (error instanceof TwelveLabsApiError) {
            return errorResponse(error.statusCode, error.code, error.message);
        }
        if (error instanceof AllRoutesFailedError) {
            return errorResponse(503, error.code, error.message);
        }
        if (error instanceof ForbiddenError) {
            return errorResponse(403, error.code, error.message);
        }
        if (error instanceof AsyncRequiredError) {
            // 409, not 422: the request is well-formed and the model exists —
            // the combination is what conflicts, and the caller fixes it by
            // retrying with async rather than by correcting a field.
            return errorResponse(409, error.code, error.message);
        }
        if (error instanceof NotEmbeddableError || error instanceof InvalidEmbedItemError) {
            return errorResponse(422, error.code, error.message);
        }
        if (error instanceof SyncModalityUnsupportedError) {
            // 422 like the `SYNC_TEXT_ONLY` it replaces: the item's modality is a
            // field the caller can correct, or it retries with async.
            return errorResponse(422, error.code, error.message);
        }
        if (error instanceof BatchTooLargeError) {
            // 413 rather than 422: nothing in the request is malformed, there is
            // simply too much of it, and the fix is to send less rather than to
            // change a value.
            return errorResponse(413, error.code, error.message);
        }
        if (error instanceof ModelVersionMismatchError) {
            // 409: the request and the catalog are each internally valid and
            // mutually incompatible — the same shape of conflict as ASYNC_REQUIRED.
            return errorResponse(409, error.code, error.message);
        }
        if (error instanceof MediaReferenceNotAllowedError) {
            return errorResponse(422, error.code, error.message);
        }
        if (error instanceof InternalLambdaRequestError) {
            // The inference function rejected the request itself. Surfaced as 422
            // and NOT retried — the handler raises this only for things a retry
            // cannot change (wrong tensor shape, over its own cap).
            return errorResponse(422, 'INVALID_EMBED_REQUEST', error.message);
        }
        if (error instanceof InternalLambdaTimeoutError) {
            // The route answers MODEL_TIMEOUT rather than an opaque 502, so
            // the caller knows to window smaller instead of assuming an outage.
            return errorResponse(504, error.code, error.message);
        }
        if (error instanceof InternalLambdaNotConfiguredError) {
            // 503, not 500: a catalog entry names a transport this deployment has
            // not wired. Nothing about the request is wrong and nothing the caller
            // does will fix it, but it is also not a bug in this request path.
            logger.error('internal-lambda transport is not configured', {
                error: error.message,
            });
            return errorResponse(503, error.code, error.message);
        }
        if (error instanceof EmbeddingShapeError) {
            return errorResponse(502, error.code, error.message);
        }

        const errMsg = error instanceof Error ? error.message : String(error);
        logger.error('Embedding failed', { error: errMsg });
        return errorResponse(500, 'INTERNAL_ERROR', 'Embedding generation failed');
    }
};
