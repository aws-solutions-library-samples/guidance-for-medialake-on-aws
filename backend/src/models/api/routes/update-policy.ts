/**
 * PATCH /models/policies/{policyId} — update a model policy.
 *
 * Validates with UpdatePolicySchema, updates with putModelPolicy,
 * publishes PolicyUpdated event.
 *
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { UpdatePolicySchema } from '../models.js';
import { getModelPolicy, putModelPolicy } from '../../infra/catalog-repository.js';
import { publishEvent } from '../../infra/event-publisher.js';
import type { ModelPolicy } from '../../domain/models.js';
import { EVENT_SOURCE, SCHEMA_VERSION } from '../../domain/events.js';

export const updatePolicy: RouteHandler = async (event, ctx, _params) => {
    const body = event.body ? JSON.parse(event.body) : {};
    const parsed = UpdatePolicySchema.safeParse(body);

    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),
            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid request body', undefined, details);
    }

    const existing = await getModelPolicy(ctx.tenantId);
    if (!existing) {
        return errorResponse(404, 'NOT_FOUND', 'No model policy configured for this tenant');
    }

    const input = parsed.data;
    const now = new Date().toISOString();

    const policy: ModelPolicy = {
        tenantId: ctx.tenantId,
        mode: input.mode,
        allowedModels: input.allowedModels,
        blockedModels: input.blockedModels,
        allowCustomModels: input.allowCustomModels,
        allowTrainingEligibleModels: input.allowTrainingEligibleModels,
        allowGlobalCrossRegionInference: input.allowGlobalCrossRegionInference,
        requireNamedAlias: input.requireNamedAlias,
        allowedLocations: input.allowedLocations,
        allowedJurisdictions: input.allowedJurisdictions,
        updatedBy: ctx.userId,
        updatedAt: now,
    };

    await putModelPolicy(policy);

    await publishEvent({
        source: EVENT_SOURCE,
        detailType: 'PolicyUpdated',
        schemaVersion: SCHEMA_VERSION,
        tenantId: ctx.tenantId,
        timestamp: now,
        mode: policy.mode,
        changes: input as unknown as Record<string, unknown>,
    });

    return jsonResponse(policy);
};
