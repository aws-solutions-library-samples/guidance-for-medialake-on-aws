/**
 * DELETE /models/aliases/{aliasId} — delete an alias.
 *
 * Publishes AliasDeleted on success.
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { getAlias, deleteAlias } from '../../infra/catalog-repository.js';
import { publishEvent } from '../../infra/event-publisher.js';
import { EVENT_SOURCE, SCHEMA_VERSION } from '../../domain/events.js';
import { isAuthorized, MODEL_PERMISSIONS } from '../../domain/authorization.js';

export const deleteAliasRoute: RouteHandler = async (_event, ctx, params) => {
    if (!isAuthorized(ctx, MODEL_PERMISSIONS.ALIAS_DELETE)) {
        return errorResponse(403, 'FORBIDDEN', 'Insufficient permissions to delete model aliases');
    }

    const aliasId = params.aliasId;

    const alias = await getAlias(ctx.tenantId, aliasId);
    if (!alias) {
        return errorResponse(404, 'NOT_FOUND', `Alias '${aliasId}' not found`);
    }
    if (alias.builtIn) {
        // Shipped prompts recommend these ids; a tenant re-points, never removes.
        return errorResponse(
            409,
            'BUILT_IN_ALIAS',
            `Alias '${aliasId}' is built in: re-point its routes instead of deleting it.`,
        );
    }

    await deleteAlias(ctx.tenantId, aliasId);

    await publishEvent({
        source: EVENT_SOURCE,
        detailType: 'AliasDeleted',
        schemaVersion: SCHEMA_VERSION,
        tenantId: ctx.tenantId,
        timestamp: new Date().toISOString(),
        aliasId,
    });

    return jsonResponse({ deleted: true, aliasId });
};
