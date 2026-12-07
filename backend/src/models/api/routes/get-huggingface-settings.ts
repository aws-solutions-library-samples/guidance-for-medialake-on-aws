/**
 * GET /models/providers/{providerId}/huggingface — what the Hugging Face provider card shows.
 *
 * The downstreams the catalog knows, each with its data posture, whether it is allowed and
 * whether its posture was accepted; the recommendation with the companies it would send
 * data to; and whether the recommendation changed since this provider last applied it.
 * Nothing here contains the token.
 */
import type { RouteHandler } from '../router.js';
import { errorResponse, jsonResponse } from '@medialake/utilities';
import { getProvider } from '../../infra/catalog-repository.js';
import { DEFAULT_HUGGINGFACE_CONFIG } from '../../domain/huggingface.js';
import {
    HUGGINGFACE_CATALOG,
    postureAllowsByDefault,
    recommendedDownstreams,
} from '../../domain/huggingface-catalog.js';

export const getHuggingFaceSettings: RouteHandler = async (_event, ctx, params) => {
    const provider = await getProvider(ctx.tenantId, params.providerId);
    if (!provider) return errorResponse(404, 'NOT_FOUND', `Provider '${params.providerId}' not found`);
    if (provider.type !== 'huggingface') {
        return errorResponse(422, 'VALIDATION_ERROR', `Provider '${params.providerId}' is not a Hugging Face provider`);
    }
    const settings = { ...DEFAULT_HUGGINGFACE_CONFIG, ...(provider.config.huggingface ?? {}) };
    const catalog = HUGGINGFACE_CATALOG;
    const allowed = new Set(settings.allowedDownstream);
    const names = [...new Set([...Object.keys(catalog.downstreams), ...settings.allowedDownstream])].sort();
    const downstreams = names.map((id) => {
        const posture = catalog.downstreams[id] ?? null;
        return {
            id,
            company: posture?.company ?? null,
            trainsOnInput: posture?.trainsOnInput ?? 'unknown',
            retention: posture?.retention ?? null,
            sources: posture?.sources ?? [],
            reviewedAt: posture?.reviewedAt ?? null,
            allowed: allowed.has(id),
            needsAcceptance: !postureAllowsByDefault(id, catalog),
            acceptance: settings.postureAcceptances?.[id] ?? null,
        };
    });
    const rec = catalog.recommendedDownstream;
    return jsonResponse({
        providerId: provider.providerId,
        billingMode: settings.billingMode,
        billTo: settings.billTo ?? null,
        // Per-downstream billing (HF account custom provider keys) is not reported by the
        // Hub API to an inference token, so it is stated as unknown.
        billingByDownstream: 'unknown',
        tokenCheck: settings.tokenCheck ?? null,
        allowedDownstream: settings.allowedDownstream,
        allowedModels: settings.allowedModels,
        downstreams,
        recommendation: {
            version: rec.version,
            byTaskGroup: { images: rec.images, video: rec.video, speech: rec.speech },
            downstreams: recommendedDownstreams(catalog).map((id) => ({
                id,
                company: catalog.downstreams[id]?.company ?? null,
                trainsOnInput: catalog.downstreams[id]?.trainsOnInput ?? 'unknown',
                needsAcceptance: !postureAllowsByDefault(id, catalog),
            })),
            appliedVersion: settings.recommendationVersion ?? null,
            changedSinceApplied:
                settings.recommendationVersion !== undefined && settings.recommendationVersion !== rec.version,
        },
        remoteModels: catalog.remote,
    });
};
