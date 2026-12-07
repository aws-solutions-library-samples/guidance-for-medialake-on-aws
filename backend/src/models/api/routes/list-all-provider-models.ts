/**
 * GET /models/provider-models — the whole synced model catalog across ALL
 * providers, with server-side search, filters, inline sort, and cursor
 * pagination.
 *
 * Powers the "Models" tab. Query params (ProviderModelsQuerySchema):
 *   q               — fuzzy text search (name / provider model id / provider name)
 *   provider_id     — restrict to one provider
 *   status          — comma-separated lifecycle statuses
 *   input_modality  — e.g. text | image | audio | video
 *   output_modality — e.g. text | image | embedding
 *   capability      — derived capability facet (chat | embed | image | …)
 *   streaming       — "true" | "false"
 *   access          — enabled | request_access (provider entitlement; absent = enabled)
 *   sort_by         — name | provider_id | status | last_synced_at (inline sort)
 *   sort_order      — asc | desc
 *   pageSize/cursor — pagination
 *
 * OpenSearch primary, DynamoDB fallback — see provider-models-query.ts.
 */

import type { RouteHandler } from '../router.js';
import { paginatedResponse, errorResponse } from '@medialake/utilities';
import { ProviderModelsQuerySchema } from '../models.js';
import { queryProviderModels } from './provider-models-query.js';

export const listAllProviderModels: RouteHandler = async (event, ctx, _params) => {
    const parsed = ProviderModelsQuerySchema.safeParse(event.queryStringParameters ?? {});
    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),
            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid query parameters', undefined, details);
    }

    const page = await queryProviderModels(ctx.tenantId, parsed.data);
    return paginatedResponse(page.items, {
        nextCursor: page.nextCursor,
        pageSize: page.pageSize,
    });
};
