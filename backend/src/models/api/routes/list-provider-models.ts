/**
 * GET /models/providers/{providerId}/models — one provider's synced models,
 * with server-side search, filters, inline sort, and cursor pagination.
 *
 * Same query contract as GET /models/provider-models (ProviderModelsQuerySchema),
 * scoped to the provider in the path. OpenSearch primary, DynamoDB fallback —
 * see provider-models-query.ts.
 *
 */

import type { RouteHandler } from '../router.js';
import { paginatedResponse, errorResponse } from '@medialake/utilities';
import { getProvider } from '../../infra/catalog-repository.js';
import { ProviderModelsQuerySchema } from '../models.js';
import { queryProviderModels } from './provider-models-query.js';

export const listProviderModels: RouteHandler = async (event, ctx, params) => {
    const providerId = params.providerId;

    const provider = await getProvider(ctx.tenantId, providerId);
    if (!provider) {
        return errorResponse(404, 'NOT_FOUND', `Provider '${providerId}' not found`);
    }

    const parsed = ProviderModelsQuerySchema.safeParse(event.queryStringParameters ?? {});
    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),
            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid query parameters', undefined, details);
    }

    const page = await queryProviderModels(ctx.tenantId, parsed.data, providerId);
    return paginatedResponse(page.items, {
        nextCursor: page.nextCursor,
        pageSize: page.pageSize,
    });
};
