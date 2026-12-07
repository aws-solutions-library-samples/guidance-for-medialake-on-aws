/**
 * PATCH /models/providers/{providerId} — update a provider.
 *
 * Validates with UpdateProviderSchema, validates credentials
 * (non-bedrock providers need non-empty credentialRef if provided, and a new
 * credentialRef must pass the same integration check as create-provider),
 * updates with updateProvider, publishes ProviderUpdated event.
 *
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { UpdateProviderSchema } from '../models.js';
import { getProvider, updateProvider as updateProviderInDb } from '../../infra/catalog-repository.js';
import { publishEvent } from '../../infra/event-publisher.js';
import { validateProviderIntegration } from '../../application/provider-credentials.js';
import {
    auditedSettings,
    patchNeedsTokenCheck,
    resolveHuggingFaceSettings,
} from '../../application/huggingface-provider-settings.js';
import { usesAwsIamAuth } from '../../domain/models.js';
import { EVENT_SOURCE, SCHEMA_VERSION } from '../../domain/events.js';

export const updateProvider: RouteHandler = async (event, ctx, params) => {
    const providerId = params.providerId;
    const body = event.body ? JSON.parse(event.body) : {};
    const parsed = UpdateProviderSchema.safeParse(body);

    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),
            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid request body', undefined, details);
    }

    const existing = await getProvider(ctx.tenantId, providerId);
    if (!existing) {
        return errorResponse(404, 'NOT_FOUND', `Provider '${providerId}' not found`);
    }

    // Credential validation: if credentialRef is being updated on a key-based
    // provider, it must be non-empty. IAM-auth providers have none to clear.
    if (
        parsed.data.credentialRef !== undefined &&
        !usesAwsIamAuth(existing.type) &&
        parsed.data.credentialRef.trim() === ''
    ) {
        return errorResponse(
            422,
            'VALIDATION_ERROR',
            `credentialRef cannot be empty for '${existing.type}' providers`,
        );
    }

    // A replacement credentialRef passes the same integration check as one given at
    // create. The type is immutable, so it is checked against the stored type.
    if (parsed.data.credentialRef !== undefined && !usesAwsIamAuth(existing.type)) {
        const refusal = await validateProviderIntegration(
            parsed.data.credentialRef,
            existing.type,
            ctx.tenantId,
        );
        if (refusal) return errorResponse(422, refusal.code, refusal.message);
    }

    // Hugging Face settings merge into the stored ones; a credential or billing change
    // re-checks the token. Other config fields keep their stored values.
    const hfPatch = parsed.data.config?.huggingface;
    const hf = await resolveHuggingFaceSettings({
        type: existing.type,
        tenantId: ctx.tenantId,
        credentialRef: parsed.data.credentialRef ?? existing.credentialRef,
        current: existing.config?.huggingface,
        patch: hfPatch,
        needsTokenCheck:
            existing.type === 'huggingface' &&
            (parsed.data.credentialRef !== undefined || patchNeedsTokenCheck(hfPatch)),
        actor: ctx.userId,
    });
    if (!hf.ok) return errorResponse(hf.status, hf.code, hf.message, undefined, hf.details);

    const now = new Date().toISOString();
    const { config: configPatch, ...rest } = parsed.data;
    const config =
        configPatch === undefined
            ? undefined
            : {
                  ...existing.config,
                  ...(configPatch.region !== undefined ? { region: configPatch.region } : {}),
                  ...(configPatch.autoSyncModels !== undefined
                      ? { autoSyncModels: configPatch.autoSyncModels }
                      : {}),
                  ...(hf.settings ? { huggingface: hf.settings } : {}),
              };
    const hfChanged =
        existing.type === 'huggingface' &&
        JSON.stringify(auditedSettings(existing.config?.huggingface)) !==
            JSON.stringify(auditedSettings(hf.settings));
    const updates = {
        ...rest,
        ...(config ? { config } : {}),
        // A credential change re-checked the token: keep that outcome even with no config patch.
        ...(!config && existing.type === 'huggingface' && parsed.data.credentialRef !== undefined && hf.settings
            ? { config: { ...existing.config, huggingface: hf.settings } }
            : {}),
        updatedAt: now,
        version: existing.version + 1,
    };

    const updated = await updateProviderInDb(
        ctx.tenantId,
        providerId,
        updates as Parameters<typeof updateProviderInDb>[2],
    );

    await publishEvent({
        source: EVENT_SOURCE,
        detailType: 'ProviderUpdated',
        schemaVersion: SCHEMA_VERSION,
        tenantId: ctx.tenantId,
        timestamp: now,
        providerId,
        changes: {
            ...(parsed.data as Record<string, unknown>),
            // Downstream, model allowlist and billing changes carry both sides.
            ...(hfChanged
                ? {
                      huggingface: {
                          before: auditedSettings(existing.config?.huggingface),
                          after: auditedSettings(hf.settings),
                      },
                  }
                : {}),
        },
    });

    return jsonResponse(updated);
};
