/**
 * POST /models/aliases — create an alias (unified router/alias).
 *
 * An alias has one route (passthrough) or many (rule_based routing). Validates
 * with CreateAliasSchema, settles the id (explicit → 409 on collision; absent →
 * derived from displayName, see domain/stable-id.ts), verifies every route
 * target exists in the synced provider-model catalog (400), creates with
 * putAlias, and publishes AliasCreated.
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { CreateAliasSchema } from '../models.js';
import { checkAliasFollowers } from '../../application/alias-fit-check.js';
import { getAlias, putAlias, getProviderModel } from '../../infra/catalog-repository.js';
import { publishEvent } from '../../infra/event-publisher.js';
import type { Alias } from '../../domain/models.js';
import { EVENT_SOURCE, SCHEMA_VERSION } from '../../domain/events.js';
import { deriveModelId } from '../../domain/stable-id.js';
import { isAuthorized, MODEL_PERMISSIONS } from '../../domain/authorization.js';

export const createAlias: RouteHandler = async (event, ctx, _params) => {
    if (!isAuthorized(ctx, MODEL_PERMISSIONS.ALIAS_CREATE)) {
        return errorResponse(403, 'FORBIDDEN', 'Insufficient permissions to create model aliases');
    }

    const body = event.body ? JSON.parse(event.body) : {};
    const parsed = CreateAliasSchema.safeParse(body);

    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),
            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid request body', undefined, details);
    }

    const input = parsed.data;

    // Settle the id. An explicit id is the caller's handle and a collision is their
    // error (409). An absent one is derived from the display name and suffixed until
    // free — the person typed one label, so the collision is ours to resolve.
    let aliasId: string;
    if (input.aliasId !== undefined) {
        const existing = await getAlias(ctx.tenantId, input.aliasId);
        if (existing) {
            return errorResponse(409, 'ALIAS_ID_CONFLICT', `Alias '${input.aliasId}' already exists`);
        }
        aliasId = input.aliasId;
    } else {
        aliasId = await deriveModelId(
            input.displayName,
            async (candidate) => (await getAlias(ctx.tenantId, candidate)) !== null,
        );
    }

    // Every route target must exist in the synced provider-model catalog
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

    // A new alias with an id something already follows (a prompt recommending it,
    // a node bound through it) is checked against its routes before it is saved.
    const skipFitCheck = input.skipFitCheck === true;
    const fitCheck = skipFitCheck
        ? null
        : await checkAliasFollowers({ aliasId, tenantId: ctx.tenantId, routes: input.routes });

    const now = new Date().toISOString();
    const alias: Alias = {
        aliasId,
        type: 'alias',
        tenantId: ctx.tenantId,
        displayName: input.displayName,
        description: input.description,
        capability: input.capability,
        routingStrategy: input.routingStrategy,
        routes: input.routes,
        retryConfig: input.retryConfig,
        status: 'active',
        enabled: input.enabled,
        teamId: input.teamId,
        tags: input.tags,
        createdBy: ctx.userId,
        createdAt: now,
        updatedAt: now,
        version: 1,
        ...(skipFitCheck ? { fitCheckSkippedBy: ctx.userId, fitCheckSkippedAt: now } : {}),
    };

    await putAlias(alias);

    await publishEvent({
        source: EVENT_SOURCE,
        detailType: 'AliasCreated',
        schemaVersion: SCHEMA_VERSION,
        tenantId: ctx.tenantId,
        timestamp: now,
        aliasId: alias.aliasId,
        displayName: alias.displayName,
        capability: alias.capability,
        routeCount: alias.routes.length,
    });

    return jsonResponse({ ...alias, ...(fitCheck ? { fitCheck } : {}) }, 201);
};
