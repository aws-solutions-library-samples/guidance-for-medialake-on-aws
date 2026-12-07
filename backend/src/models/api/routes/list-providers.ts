/**
 * GET /models/providers — list providers.
 *
 * DynamoDB Query with PK + SK begins_with PROVIDER#.
 *
 */

import type { RouteHandler } from '../router.js';
import { paginatedResponse } from '@medialake/utilities';
import { listProviders as listProvidersFromDb } from '../../infra/catalog-repository.js';

export const listProviders: RouteHandler = async (_event, ctx, _params) => {
    const providers = await listProvidersFromDb(ctx.tenantId);
    return paginatedResponse(providers);
};
