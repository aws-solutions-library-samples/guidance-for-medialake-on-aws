/**
 * GET /models/provider-models/facets — the filterable provider values that
 * actually exist in the catalog.
 *
 *   ?provider_id=bedrock   scope to one inference provider (the provider screen)
 *
 * Returns two DISTINCT axes, which the catalog previously conflated under a
 * single "Provider" label:
 *   - inferenceProviders — the platform serving the model (bedrock, fal, …),
 *     which owns credentials, region, and the invocation protocol
 *   - modelProviders — who published the model (Anthropic, Amazon, Mistral, …)
 *
 * One inference provider fronts many publishers, and one publisher is served by
 * many platforms, so neither list can be derived from the other.
 *
 * OpenSearch terms aggregation, with a DynamoDB fallback that counts the same
 * values in memory (the fallback path exists for a cold index — see
 * provider-models-query.ts).
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { Logger } from '@aws-lambda-powertools/logger';
import { listAllProviderModels } from '../../infra/catalog-repository.js';
import {
    searchProviderModelFacets,
    type FacetValue,
    type ProviderModelFacets,
} from '../../infra/search-client.js';

const logger = new Logger({ serviceName: 'models-provider-model-facets' });

/** Count distinct values, most frequent first, then alphabetical. */
function tally(values: string[]): FacetValue[] {
    const counts = new Map<string, number>();
    for (const value of values) {
        if (!value) continue;
        counts.set(value, (counts.get(value) ?? 0) + 1);
    }
    return [...counts.entries()]
        .map(([value, count]) => ({ value, count }))
        .sort((a, b) => b.count - a.count || a.value.localeCompare(b.value));
}

async function facetsViaDynamo(
    tenantId: string,
    providerId?: string,
): Promise<ProviderModelFacets> {
    const records = await listAllProviderModels(tenantId, providerId);
    return {
        inferenceProviders: tally(records.map((r) => r.providerId)),
        modelProviders: tally(records.map((r) => r.providerName ?? '')),
    };
}

export const providerModelFacets: RouteHandler = async (event, ctx, params) => {
    // The provider screen passes it in the path; the global tab as a query param.
    const providerId = params.providerId ?? event.queryStringParameters?.provider_id ?? undefined;

    try {
        const facets = await searchProviderModelFacets(ctx.tenantId, providerId);
        // An empty result is indistinguishable from a cold index, and a filter
        // with no options is useless — fall back rather than render nothing.
        if (facets.modelProviders.length === 0 && facets.inferenceProviders.length === 0) {
            return jsonResponse(await facetsViaDynamo(ctx.tenantId, providerId));
        }
        return jsonResponse(facets);
    } catch (error) {
        const errMsg = error instanceof Error ? error.message : String(error);
        logger.warn('OpenSearch facet aggregation failed; falling back to DynamoDB', {
            error: errMsg,
        });
        try {
            return jsonResponse(await facetsViaDynamo(ctx.tenantId, providerId));
        } catch (fallbackError) {
            const msg =
                fallbackError instanceof Error ? fallbackError.message : String(fallbackError);
            logger.error('Provider-model facet lookup failed', { error: msg });
            return errorResponse(502, 'FACETS_UNAVAILABLE', 'Could not load filter options');
        }
    }
};
