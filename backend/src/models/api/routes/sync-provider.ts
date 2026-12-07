/**
 * POST /models/providers/{providerId}/sync — trigger immediate model discovery.
 *
 * Validates the provider exists (404 if not), then asynchronously invokes the
 * catalog-sync worker Lambda with a ManualSyncRequested payload. The worker
 * runs the REAL sync (discovery, upserts, pricing, deprecations, events) and
 * updates the provider's lastSyncedAt/modelCount when it finishes.
 *
 * Deliberately does NOT gate on autoSyncModels: that flag controls the
 * NIGHTLY schedule, and "sync this provider now" is exactly what a user with
 * auto-sync disabled needs.
 *
 * Returns 202 Accepted with { providerId, status, message }.
 *
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { Logger } from '@aws-lambda-powertools/logger';
import { getProvider } from '../../infra/catalog-repository.js';
import { requestManualSync } from '../../infra/sync-invoker.js';

const logger = new Logger({ serviceName: 'models-sync-provider' });

export const syncProvider: RouteHandler = async (_event, ctx, params) => {
    const providerId = params.providerId;

    const provider = await getProvider(ctx.tenantId, providerId);
    if (!provider) {
        return errorResponse(404, 'NOT_FOUND', `Provider '${providerId}' not found`);
    }

    try {
        await requestManualSync(ctx.tenantId, providerId);
    } catch (error) {
        const errMsg = error instanceof Error ? error.message : String(error);
        logger.error('Failed to dispatch manual catalog sync', { providerId, error: errMsg });
        return errorResponse(
            502,
            'SYNC_DISPATCH_FAILED',
            'Could not start the catalog sync — try again shortly',
        );
    }

    return jsonResponse(
        {
            providerId,
            status: 'sync_started',
            message:
                'Catalog sync started. Model counts and lastSyncedAt update when it completes (typically under a minute for Bedrock).',
        },
        202,
    );
};
