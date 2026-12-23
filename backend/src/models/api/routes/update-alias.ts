/**
 * PATCH /models/aliases/{aliasId} — update an alias.
 *
 * Validates with UpdateAliasSchema, checks existence (404), verifies any new
 * route targets exist in the catalog (400), updates with updateAlias, and
 * publishes AliasUpdated.
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { UpdateAliasSchema } from '../models.js';
import { checkAliasFollowers } from '../../application/alias-fit-check.js';
import { getAlias, updateAlias, getProviderModel } from '../../infra/catalog-repository.js';
import { publishEvent } from '../../infra/event-publisher.js';
import { EVENT_SOURCE, SCHEMA_VERSION } from '../../domain/events.js';
import { isAuthorized, MODEL_PERMISSIONS } from '../../domain/authorization.js';

export const updateAliasRoute: RouteHandler = async (event, ctx, params) => {
    if (!isAuthorized(ctx, MODEL_PERMISSIONS.ALIAS_UPDATE)) {
        return errorResponse(403, 'FORBIDDEN', 'Insufficient permissions to update model aliases');
    }

    const aliasId = params.aliasId;
    const body = event.body ? JSON.parse(event.body) : {};
    const parsed = UpdateAliasSchema.safeParse(body);

    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),
            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid request body', undefined, details);
    }

    const existing = await getAlias(ctx.tenantId, aliasId);
    if (!existing) {
        return errorResponse(404, 'NOT_FOUND', `Alias '${aliasId}' not found`);
    }

    const input = parsed.data;

    // A built-in alias may be re-pointed, never switched off or retired.
    if (existing.builtIn && (input.enabled === false || (input.status && input.status !== 'active'))) {
        return errorResponse(
            409,
            'BUILT_IN_ALIAS',
            `Alias '${aliasId}' is built in: it can be re-pointed but not disabled or retired.`,
        );
    }

    // The schema can only check strategy/route consistency when both are in the
    // body. Re-check against the MERGED alias so switching an existing alias to
    // `weighted` without touching its routes (or vice versa) cannot leave it
    // with no positive weight.
    const mergedStrategy = input.routingStrategy ?? existing.routingStrategy;
    const mergedRoutes = input.routes ?? existing.routes;
    if (
        mergedStrategy === 'weighted' &&
        mergedRoutes.length > 1 &&
        !mergedRoutes.some((r) => (r.conditions?.weight ?? 0) > 0)
    ) {
        return errorResponse(
            422,
            'VALIDATION_ERROR',
            'A weighted alias needs conditions.weight > 0 on at least one route',
        );
    }

    // If routes change, every new target must exist in the synced catalog
    if (input.routes) {
        const missing: string[] = [];
        for (const route of input.routes) {
            const pm = await getProviderModel(
                ctx.tenantId,
                route.target.providerId,
                route.target.providerModelId,
            );
            if (!pm) {
                missing.push(`${route.target.providerId}/${route.target.providerModelId}`);
            }
        }
        if (missing.length > 0) {
            return errorResponse(
                400,
                'PROVIDER_MODEL_NOT_FOUND',
                `Referenced provider model(s) not found in catalog: ${missing.join(', ')}`,
            );
        }
    }

    // A route change is checked against every prompt and node that follows the
    // alias before it is saved; the editor confirms what becomes cannot_run.
    const { skipFitCheck, ...changes } = input;
    const fitCheck =
        changes.routes && !skipFitCheck
            ? await checkAliasFollowers({ aliasId, tenantId: ctx.tenantId, routes: changes.routes })
            : null;

    const now = new Date().toISOString();
    const updated = await updateAlias(ctx.tenantId, aliasId, {
        ...changes,
        ...(changes.routes && skipFitCheck ? { fitCheckSkippedBy: ctx.userId, fitCheckSkippedAt: now } : {}),
        // A built-in alias that was waiting for its default model is ready once a
        // person points it at a model that exists (checked above).
        ...(existing.builtIn && input.routes ? { readiness: 'ready' as const, readinessReason: '' } : {}),
        updatedAt: now,
        version: existing.version + 1,
    });

    await publishEvent({
        source: EVENT_SOURCE,
        detailType: 'AliasUpdated',
        schemaVersion: SCHEMA_VERSION,
        tenantId: ctx.tenantId,
        timestamp: now,
        aliasId,
        changes: changes as unknown as Record<string, unknown>,
    });

    return jsonResponse({ ...updated, ...(fitCheck ? { fitCheck } : {}) });
};
