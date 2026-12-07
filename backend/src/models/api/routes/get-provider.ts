/**
 * GET /models/providers/{providerId} — get a provider by ID.
 *
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { getProvider as getProviderFromDb } from '../../infra/catalog-repository.js';

export const getProvider: RouteHandler = async (_event, ctx, params) => {
    const providerId = params.providerId;
    const provider = await getProviderFromDb(ctx.tenantId, providerId);

    if (!provider) {
        return errorResponse(404, 'NOT_FOUND', `Provider '${providerId}' not found`);
    }

    return jsonResponse(provider);
};
