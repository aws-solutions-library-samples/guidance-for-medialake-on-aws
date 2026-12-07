/**
 * DELETE /models/providers/{providerId} — delete a provider.
 *
 * Checks system provider protection (autoPopulated), checks whether the
 * provider's models are referenced by any alias route (returns 409 with
 * details), cascades model removal (marks the provider's ProviderModels as
 * status 'removed'), and publishes a ProviderDeleted event.
 *
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import {
    getProvider,
    deleteProvider as deleteProviderFromDb,
    listAliases,
    listProviderModels,
    updateProviderModelStatus,
} from '../../infra/catalog-repository.js';
import { publishEvent } from '../../infra/event-publisher.js';
import { EVENT_SOURCE, SCHEMA_VERSION } from '../../domain/events.js';

export const deleteProvider: RouteHandler = async (_event, ctx, params) => {
    const providerId = params.providerId;

    const provider = await getProvider(ctx.tenantId, providerId);
    if (!provider) {
        return errorResponse(404, 'NOT_FOUND', `Provider '${providerId}' not found`);
    }

    // System provider protection — auto-populated providers cannot be deleted
    if (provider.autoPopulated) {
        return errorResponse(
            409,
            'CANNOT_DELETE_SYSTEM_PROVIDER',
            `Cannot delete the system '${providerId}' provider`,
        );
    }

    // The provider's synced models (source of truth for the catalog)
    const providerModels = await listProviderModels(ctx.tenantId, providerId, 1000);

    // Check whether any alias route targets a model from this provider
    const { items: aliases } = await listAliases(ctx.tenantId, 1000);
    const inUseAliases = aliases.filter((alias) =>
        alias.routes.some((route) => route.target.providerId === providerId),
    );

    if (inUseAliases.length > 0) {
        const details = inUseAliases.map((alias) => ({
            field: alias.aliasId,
            message: `Alias '${alias.displayName}' references ${alias.routes
                .filter((route) => route.target.providerId === providerId)
                .map((route) => route.target.providerModelId)
                .join(', ')}`,
        }));

        return errorResponse(
            409,
            'PROVIDER_IN_USE',
            `Cannot delete provider — its models are referenced by ${inUseAliases.length} alias(es)`,
            undefined,
            details,
        );
    }

    // Cascade: mark all of the provider's models as 'removed'
    const now = new Date().toISOString();
    for (const pm of providerModels) {
        await updateProviderModelStatus(ctx.tenantId, providerId, pm.providerModelId, 'removed');
    }

    await deleteProviderFromDb(ctx.tenantId, providerId);

    await publishEvent({
        source: EVENT_SOURCE,
        detailType: 'ProviderDeleted',
        schemaVersion: SCHEMA_VERSION,
        tenantId: ctx.tenantId,
        timestamp: now,
        providerId,
    });

    return jsonResponse({
        deleted: true,
        providerId,
        modelsRemoved: providerModels.length,
    });
};
