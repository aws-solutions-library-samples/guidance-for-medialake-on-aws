/**
 * GET /models/policies — list model policies.
 *
 * Returns the tenant's model policy (singleton per tenant) as an array.
 * DynamoDB GetItem with PK + SK = MODEL_POLICY.
 *
 */

import type { RouteHandler } from '../router.js';
import { paginatedResponse } from '@medialake/utilities';
import { getModelPolicy } from '../../infra/catalog-repository.js';

export const listPolicies: RouteHandler = async (_event, ctx, _params) => {
    const policy = await getModelPolicy(ctx.tenantId);
    const items = policy ? [policy] : [];
    return paginatedResponse(items);
};
