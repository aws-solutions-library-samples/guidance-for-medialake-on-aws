/**
 * POST /models/providers — create a provider.
 *
 * Validates with CreateProviderSchema, checks uniqueness,
 * validates credentials (non-bedrock providers need credentialRef),
 * creates with putProvider, publishes ProviderCreated event.
 *
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { CreateProviderSchema } from '../models.js';
import { getProvider, putProvider } from '../../infra/catalog-repository.js';
import { validateProviderIntegration } from '../../application/provider-credentials.js';
import { resolveHuggingFaceSettings } from '../../application/huggingface-provider-settings.js';
import { publishEvent } from '../../infra/event-publisher.js';
import type { Provider, ProviderType } from '../../domain/models.js';
import { usesAwsIamAuth } from '../../domain/models.js';
import { EVENT_SOURCE, SCHEMA_VERSION } from '../../domain/events.js';

/**
 * Provider types that exist once per tenant under a FIXED provider id.
 *
 * Everything that serves AudioShake names the provider by its type: the synced catalog
 * rows are written under `audioshake`, the worker resolves the key from the provider
 * record `audioshake`, a job is routed to the AudioShake path on `provider ===
 * 'audioshake'`, each stem is resolved as `audioshake/<id>`, and the shipped templates
 * default to `audioshake/<model>`. Onboarded under any other id, the provider would sync
 * rows it cannot reach and fail every job with a missing credential — so the id is
 * refused here, at onboarding, naming the one it must be.
 */
export const FIXED_PROVIDER_IDS: Readonly<Partial<Record<ProviderType, string>>> = Object.freeze({
    audioshake: 'audioshake',
});

export const createProvider: RouteHandler = async (event, ctx, _params) => {
    const body = event.body ? JSON.parse(event.body) : {};
    const parsed = CreateProviderSchema.safeParse(body);

    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),
            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid request body', undefined, details);
    }

    const input = parsed.data;

    const fixedId = FIXED_PROVIDER_IDS[input.type];
    if (fixedId && input.providerId !== fixedId) {
        return errorResponse(
            422,
            'VALIDATION_ERROR',
            `Provider type '${input.type}' must use the provider ID '${fixedId}': its models, ` +
                'jobs and the shipped pipeline templates refer to it by that ID.',
            undefined,
            [{ field: 'providerId', message: `must be '${fixedId}' for provider type '${input.type}'` }],
        );
    }

    // Credential validation: key-based providers require a credentialRef.
    // IAM-auth providers (bedrock, aws-transcribe) use the service's own identity.
    if (!usesAwsIamAuth(input.type) && (!input.credentialRef || input.credentialRef.trim() === '')) {
        return errorResponse(
            422,
            'VALIDATION_ERROR',
            `credentialRef is required for '${input.type}' providers`,
        );
    }

    // Validate that the referenced integration exists and is compatible
    if (!usesAwsIamAuth(input.type) && input.credentialRef) {
        const refusal = await validateProviderIntegration(input.credentialRef, input.type, ctx.tenantId);
        if (refusal) return errorResponse(422, refusal.code, refusal.message);
    }

    // Check uniqueness
    // Hugging Face: shape checks, then the whoami-v2 token check.
    const hf = await resolveHuggingFaceSettings({
        type: input.type,
        tenantId: ctx.tenantId,
        credentialRef: input.credentialRef,
        current: undefined,
        patch: input.type === 'huggingface' ? (input.config.huggingface ?? {}) : input.config.huggingface,
        needsTokenCheck: true,
        actor: ctx.userId,
    });
    if (!hf.ok) return errorResponse(hf.status, hf.code, hf.message, undefined, hf.details);

    const existing = await getProvider(ctx.tenantId, input.providerId);
    if (existing) {
        return errorResponse(409, 'PROVIDER_ID_CONFLICT', `Provider '${input.providerId}' already exists`);
    }

    const now = new Date().toISOString();
    const provider: Provider = {
        providerId: input.providerId,
        tenantId: ctx.tenantId,
        displayName: input.displayName,
        type: input.type,
        status: 'active',
        credentialRef: input.credentialRef,
        config: {
            region: input.config.region,
            autoSyncModels: input.config.autoSyncModels,
            ...(hf.settings ? { huggingface: hf.settings } : {}),
        },
        // A provider that has never been health checked is `unknown`, not `healthy`.
        // `lastHealthCheck` is null on the very next line, so recording `healthy` here
        // asserted a check that had not happened.
        healthBand: 'unknown',
        lastHealthCheck: null,
        lastSyncedAt: null,
        modelCount: 0,
        autoPopulated: false,
        createdBy: ctx.userId,
        createdAt: now,
        updatedAt: now,
        version: 1,
    };

    await putProvider(provider);

    await publishEvent({
        source: EVENT_SOURCE,
        detailType: 'ProviderCreated',
        schemaVersion: SCHEMA_VERSION,
        tenantId: ctx.tenantId,
        timestamp: now,
        providerId: provider.providerId,
        displayName: provider.displayName,
        type: provider.type,
    });

    return jsonResponse(provider, 201);
};
