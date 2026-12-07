/**
 * Deprecation detector — compares existing catalog models with newly
 * discovered models to detect status transitions.
 *
 * Models no longer in the provider list → status updated to 'removed'.
 * Publishes ModelStatusChanged event for each transition and
 * CatalogSynced event per provider.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { ProviderModel } from '../../domain/models.js';
import type {
    ModelStatusChangedEvent,
    CatalogSyncedEvent,
} from '../../domain/events.js';
import { EVENT_SOURCE, SCHEMA_VERSION } from '../../domain/events.js';

const logger = new Logger({ serviceName: 'deprecation-detector' });

/** Result of a deprecation detection run for a single provider. */
export interface DeprecationResult {
    added: number;
    updated: number;
    deprecated: number;
    removed: number;
    events: (ModelStatusChangedEvent | CatalogSyncedEvent)[];
}

/**
 * Detect which existing models are no longer present in the provider's
 * current model list and build the appropriate events.
 *
 * @param tenantId - Tenant scope
 * @param providerId - Provider being synced
 * @param existingModels - Models currently in the catalog for this provider
 * @param discoveredModels - Models just fetched from the provider API
 * @param added - Count of newly added models (from upsert phase)
 * @param updated - Count of updated models (from upsert phase)
 */
export function detectDeprecations(
    tenantId: string,
    providerId: string,
    existingModels: ProviderModel[],
    discoveredModels: ProviderModel[],
    added: number,
    updated: number,
): DeprecationResult {
    const discoveredIds = new Set(discoveredModels.map((m) => m.providerModelId));
    const now = new Date().toISOString();

    const events: (ModelStatusChangedEvent | CatalogSyncedEvent)[] = [];
    let removed = 0;

    // Find models that exist in catalog but are no longer in provider list
    for (const existing of existingModels) {
        if (
            !discoveredIds.has(existing.providerModelId) &&
            existing.status === 'active'
        ) {
            logger.info('Model removed by provider', {
                providerId,
                providerModelId: existing.providerModelId,
            });

            events.push({
                source: EVENT_SOURCE,
                detailType: 'ModelStatusChanged',
                schemaVersion: SCHEMA_VERSION,
                tenantId,
                timestamp: now,
                modelId: existing.providerModelId,
                oldStatus: 'active',
                newStatus: 'removed',
                reason: 'Model no longer available from provider',
            });

            removed++;
        }
    }

    // CatalogSynced event for this provider
    events.push({
        source: EVENT_SOURCE,
        detailType: 'CatalogSynced',
        schemaVersion: SCHEMA_VERSION,
        tenantId,
        timestamp: now,
        providerId,
        modelsDiscovered: discoveredModels.length,
        added,
        updated,
        deprecated: 0,
        removed,
    });

    return { added, updated, deprecated: 0, removed, events };
}
