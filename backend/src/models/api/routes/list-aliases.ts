/**
 * GET /models/aliases — list aliases (DynamoDB, cursor-paginated).
 */

import type { RouteHandler } from '../router.js';
import { paginatedResponse } from '@medialake/utilities';
import { listAliases } from '../../infra/catalog-repository.js';

export const listAliasesRoute: RouteHandler = async (event, ctx, _params) => {
    const qs = event.queryStringParameters ?? {};
    const pageSize = qs.page_size ? Math.min(Math.max(Number(qs.page_size), 1), 100) : 20;
    const cursor = qs.cursor ?? undefined;

    const result = await listAliases(ctx.tenantId, pageSize, cursor);

    return paginatedResponse(result.items, {
        nextCursor: result.cursor,
        pageSize,
    });
};
