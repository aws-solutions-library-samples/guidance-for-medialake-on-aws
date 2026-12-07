/**
 * POST /models/rerank — score candidate documents against a query.
 *
 * A cross-encoder relevance pass. Search calls it to reorder an already-retrieved window
 * anything holding a candidate list and a query can.
 *
 * ## It returns SCORES, never a reordered list
 *
 * The caller owns the ordering, because the caller holds rows this service never sees: a row
 * whose text did not render, a diversity cap that has already fired, a page boundary. Handing
 * back a sorted list would make every caller reconstruct which of ITS rows each entry was —
 * and reconstruct it from a position in a list this service reordered, which is precisely how
 * a score lands on the wrong row.
 *
 * Each score therefore carries the INDEX of the document it belongs to. Cohere's rerank API
 * returns results sorted by score, so an index-free response read positionally assigns the top
 * score to whichever document was sent first.
 *
 * ## The capability is asserted here, not assumed
 *
 * `rerank` is a DECLARED capability (see `deriveCapabilities`): it cannot be inferred from
 * modalities, because a cross-encoder is text-in/text-out and indistinguishable from a chat
 * model by shape. So an alias can point at anything. A chat model handed a rerank body answers
 * with prose — no scores, no error — and a caller that trusted the resolution would report
 * reranking as applied while nothing was reordered. That is the failure a capability filter
 * exists to prevent, so this route refuses a model that does not declare it, with a 422 rather
 * than a 500: the request is well-formed and the model exists, and the fix is to repoint the
 * alias.
 *
 * ## Cost
 *
 * Recorded as `requests`, not tokens. Cohere Rerank on Bedrock is published per 1,000 queries
 * and consumes no tokens at all, so a token-shaped usage record prices every rerank at exactly
 * zero.
 *
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse, newId } from '@medialake/utilities';
import { readCallerAttribution } from './invoke.js';
import { Logger } from '@aws-lambda-powertools/logger';
import { RerankRequestSchema } from '../models.js';
import {
    resolveModelReference,
    coerceModelReference,
    modelReferenceLabel,
    NotFoundError,
    AllRoutesFailedError,
} from '../../domain/catalog-resolver.js';
import { validateModelPolicy, ForbiddenError } from '../../domain/policy-checker.js';
import { calculateCost } from '../../domain/cost-calculator.js';
import { nativeRerankAll } from '../../infra/bedrock-native.js';
import { getModelPolicy } from '../../infra/catalog-repository.js';
import { writeInvocationRecord } from '../../infra/invocation-repository.js';
import { publishEvent } from '../../infra/event-publisher.js';
import { EVENT_SOURCE, SCHEMA_VERSION } from '../../domain/events.js';
import type { RequestContext as DomainRequestContext } from '../../domain/models.js';

const logger = new Logger({ serviceName: 'models-rerank' });

export const rerank: RouteHandler = async (event, ctx, _params) => {
    const startTime = Date.now();
    const invocationId = newId();

    const body = event.body ? JSON.parse(event.body) : {};
    // Who is calling, so this invocation appears in the by-caller spend view
    // instead of under "Unattributed". This route wrote its ledger row without a
    // caller, so even a client that DID send X-Source-Service was reported as
    // anonymous.
    const caller = readCallerAttribution(event.headers, body);
    const parsed = RerankRequestSchema.safeParse(body);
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

    try {
        const resolvedModel = await resolveModelReference(modelRef, domainCtx);
        const aliasId = resolvedModel.source?.kind === 'alias' ? resolvedModel.source.aliasId : null;
        const routeIndex =
            resolvedModel.source?.kind === 'alias' ? resolvedModel.source.routeIndex : null;

        if (resolvedModel.status === 'removed') {
            return errorResponse(410, 'MODEL_REMOVED', `Model '${refLabel}' has been removed`);
        }
        if (resolvedModel.status === 'deprecated') {
            logger.warn('Reranking with deprecated model', {
                modelId: resolvedModel.modelId,
                deprecation: resolvedModel.deprecation,
            });
        }

        const policy = await getModelPolicy(ctx.tenantId);
        validateModelPolicy(policy, resolvedModel);

        // The boundary check that gives this route its point. Before any provider call, so a
        // mispointed alias costs nothing and names its own defect.
        if (!resolvedModel.capabilities.includes('rerank')) {
            return errorResponse(
                422,
                'CAPABILITY_NOT_DECLARED',
                `Model '${refLabel}' does not declare the 'rerank' capability. A cross-encoder ` +
                    `is text-in/text-out, so this cannot be inferred from the model's ` +
                    `modalities — an alias must declare it. Reranking with a chat model returns ` +
                    `prose rather than scores, which reorders nothing while appearing to work.`,
            );
        }

        const results = await nativeRerankAll(resolvedModel, request.query, request.documents);
        const latencyMs = Date.now() - startTime;

        // Per QUERY, not per document: that is the unit Bedrock publishes for this family, and
        // one call is one query however many documents it carried.
        const usage = { requests: 1 };
        const cost = calculateCost(resolvedModel, usage);

        const response = {
            results,
            provider: resolvedModel.providerId,
            usage,
            diagnostics: {
                invocationId,
                resolvedModelId: resolvedModel.modelId,
                providerModelId: resolvedModel.providerModelId,
                region: resolvedModel.region,
                // How many of the documents came back with a usable score. Reported because
                // the difference between this and `documents.length` is invisible otherwise,
                // and a caller reordering on a partial response would leave the remainder
                // wherever it already was while believing every row had been judged.
                documentsSent: request.documents.length,
                documentsScored: results.length,
                latencyMs,
            },
        };

        // Awaited, not fire-and-forget: an un-awaited write races the Lambda freeze and
        // silently under-counts usage. Each `.catch` keeps a tracking failure from failing the
        // rerank — the scores are already computed and the caller is owed them.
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
                invocationType: 'rerank',
                ...caller,
                mode: 'sync',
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
                logicalModelId: resolvedModel.modelId,
                provider: resolvedModel.providerId,
                providerModelId: resolvedModel.providerModelId,
                invocationType: 'rerank',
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
        if (error instanceof AllRoutesFailedError) {
            return errorResponse(503, error.code, error.message);
        }
        if (error instanceof ForbiddenError) {
            return errorResponse(403, error.code, error.message);
        }
        logger.error('Rerank failed', { error: String(error), model: refLabel });
        return errorResponse(
            502,
            'PROVIDER_ERROR',
            `Reranking failed for model '${refLabel}': ${String(error)}`,
        );
    }
};
