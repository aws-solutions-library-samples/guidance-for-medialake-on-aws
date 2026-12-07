/**
 * GET /models/aliases/{aliasId} — get an alias by id.
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { getAlias } from '../../infra/catalog-repository.js';

export const getAliasRoute: RouteHandler = async (_event, ctx, params) => {
    const aliasId = params.aliasId;
    const alias = await getAlias(ctx.tenantId, aliasId);

    if (!alias) {
        return errorResponse(404, 'NOT_FOUND', `Alias '${aliasId}' not found`);
    }

    return jsonResponse(alias);
};
