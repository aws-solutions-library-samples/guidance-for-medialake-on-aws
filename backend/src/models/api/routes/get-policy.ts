/**
 * GET /models/policies/{policyId} — get a model policy.
 *
 * Since there's one policy per tenant, policyId is ignored and
 * the tenant's policy is returned.
 *
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { getModelPolicy } from '../../infra/catalog-repository.js';

export const getPolicy: RouteHandler = async (_event, ctx, _params) => {
    const policy = await getModelPolicy(ctx.tenantId);

    if (!policy) {
        return errorResponse(404, 'NOT_FOUND', 'No model policy configured for this tenant');
    }

    return jsonResponse(policy);
};
