/**
 * GET /models/search — fuzzy search across the model catalog (aliases).
 *
 * Uses OpenSearch via searchModels() from search-client.ts.
 * Falls back to DynamoDB (listAliases) if OpenSearch is unavailable.
 *
 * Query params:
 *   q          — fuzzy text search (required for relevance ranking)
 *   status     — filter by model status (comma-separated)
 *   capabilities — filter by capabilities (comma-separated)
 *   provider_id — filter by provider
 *   tags       — filter by tags (comma-separated, all must match)
 *   is_default — filter by default flag ("true"/"false")
 *   page_size  — 1–100, default 20
 *   cursor     — base64-encoded search_after cursor
 *
 */

import type { RouteHandler } from '../router.js';
import { paginatedResponse } from '@medialake/utilities';
import { searchModels } from '../../infra/search-client.js';
import { listAliases } from '../../infra/catalog-repository.js';
import type { SearchOptions } from '../../infra/search-client.js';
import type { Capability, ModelStatus, ProviderType } from '../../domain/models.js';

export const searchModelsRoute: RouteHandler = async (event, ctx, _params) => {
    const qs = event.queryStringParameters ?? {};

    const pageSize = qs.page_size
        ? Math.min(Math.max(Number(qs.page_size), 1), 100)
        : 20;
    const cursor = qs.cursor ?? undefined;

    const options: SearchOptions = {
        query: qs.q ?? undefined,
        pageSize,
        cursor,
    };

    // Parse optional filters
    if (qs.status) {
        const statuses = qs.status.split(',').map((s) => s.trim()) as ModelStatus[];
        options.status = statuses.length === 1 ? statuses[0] : statuses;
    }
    if (qs.capabilities) {
        const caps = qs.capabilities.split(',').map((c) => c.trim()) as Capability[];
        options.capabilities = caps.length === 1 ? caps[0] : caps;
    }
    if (qs.provider_id) {
        options.providerId = qs.provider_id as ProviderType;
    }
    if (qs.tags) {
        options.tags = qs.tags.split(',').map((t) => t.trim());
    }
    if (qs.is_default !== undefined && qs.is_default !== null) {
        options.isDefault = qs.is_default === 'true';
    }

    try {
        const result = await searchModels(ctx.tenantId, options);
        return paginatedResponse(result.items, {
            nextCursor: result.nextCursor,
            pageSize: result.pageSize,
        });
    } catch {
        // Fallback to DynamoDB (aliases) if OpenSearch is unavailable
        const result = await listAliases(ctx.tenantId, pageSize, cursor);
        return paginatedResponse(result.items, {
            nextCursor: result.cursor,
            pageSize,
        });
    }
};
