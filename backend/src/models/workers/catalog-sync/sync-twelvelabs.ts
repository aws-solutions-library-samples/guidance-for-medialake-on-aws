/**
 * TwelveLabs model discovery.
 *
 * TwelveLabs publishes no model-listing endpoint — the generative models are
 * named in its documentation and referenced by `model_name` on every request. So
 * unlike the Bedrock/Fireworks/fal syncs this is a static catalog rather than a
 * live fetch, and it says so plainly instead of calling a `/models` route that
 * does not exist and reporting an empty catalog on the 404.
 *
 * The credential is still verified against the live API, because an entry in the
 * catalog that cannot actually be invoked is worse than no entry: the model
 * picker would offer it and every invocation would 401.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { ProviderModel } from '../../domain/models.js';

const logger = new Logger({ serviceName: 'catalog-sync-twelvelabs' });

const TWELVELABS_API_BASE = 'https://api.twelvelabs.io/v1.3';

/** Injectable for tests. */
let fetchFn: typeof globalThis.fetch = globalThis.fetch;

export function _setFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}

export function _resetFetchFn(): void {
    fetchFn = globalThis.fetch;
}

/**
 * The TwelveLabs models this service can invoke.
 *
 * Two kinds, distinguished by OUTPUT modality, because that is what the catalog
 * derives capabilities from (`deriveCapabilities`):
 *
 *   - **Pegasus** (`text` out) — video analysis and time-coded segmentation,
 *     reached through `/invoke` with `mode: video-analyze`.
 *   - **Marengo** (`embedding` out) — reached through `/embed`. It derives
 *     `embed`, not `video-analyze`, so a model picker filtering on capability
 *     can never offer it to an analysis node (the reason Marengo was once left
 *     out of this list entirely).
 *
 * Marengo 3.5 only. Marengo 3.0 is served by Bedrock in this deployment, and the
 * two generations produce INCOMPATIBLE 512-d spaces; `metadata.family` records
 * the space so an index and a search channel can refuse to mix them.
 *
 * Pegasus 1.6 is deliberately absent until it is enabled for the account —
 * TwelveLabs answers `pegasus1.6 is not available for this account`, and a
 * catalog entry that every invocation 400s is worse than no entry.
 */
const TWELVELABS_MODELS: readonly {
    id: string;
    name: string;
    kind: 'generative' | 'embedding';
    family: string;
    deprecated?: boolean;
    maxInputTokens?: number;
    maxOutputTokens?: number;
}[] = [
    {
        id: 'pegasus1.5',
        name: 'Pegasus 1.5',
        kind: 'generative',
        family: 'pegasus-1.5',
        // Shared 261,120-token window for input and output; responses up to 98,304.
        maxInputTokens: 261_120,
        maxOutputTokens: 98_304,
    },
    { id: 'pegasus1.2', name: 'Pegasus 1.2', kind: 'generative', family: 'pegasus-1.2', deprecated: true },
    { id: 'marengo3.5', name: 'Marengo 3.5 (TwelveLabs)', kind: 'embedding', family: 'marengo-3.5' },
];

/**
 * Return the TwelveLabs catalog for a tenant, after confirming the key works.
 *
 * A failed verification throws rather than returning an empty list, so the sync
 * reports a credential problem instead of silently removing every TwelveLabs
 * model from the catalog on the next reconcile.
 */
export async function syncTwelveLabsModels(
    tenantId: string,
    apiKey: string,
): Promise<ProviderModel[]> {
    logger.info('Verifying TwelveLabs credentials');

    const response = await fetchFn(`${TWELVELABS_API_BASE}/indexes?page_limit=1`, {
        method: 'GET',
        // A bare `x-api-key`, not a bearer token.
        headers: { 'x-api-key': apiKey },
    });

    if (!response.ok) {
        const body = await response.text().catch(() => '');
        throw new Error(`TwelveLabs API returned ${response.status}: ${body.slice(0, 300)}`);
    }

    const lastSyncedAt = new Date().toISOString();
    const models = TWELVELABS_MODELS.map(
        (model): ProviderModel => ({
            providerId: 'twelvelabs',
            tenantId,
            providerModelId: model.id,
            modelName: model.name,
            providerName: 'TwelveLabs',
            // TwelveLabs is a single global endpoint with no region selection;
            // recorded as the deployment default so cost keys stay uniform.
            region: 'us-east-1',
            ...(model.kind === 'generative'
                ? {
                      // Text accompanies the video as the prompt, so both are inputs.
                      inputModalities: ['video', 'image', 'text'],
                      outputModalities: ['text'],
                  }
                : {
                      // Marengo 3.5 also embeds PDFs, which the embed route does not
                      // yet accept as a modality; listed here only once it does.
                      inputModalities: ['text', 'image', 'video', 'audio'],
                      outputModalities: ['embedding'],
                  }),
            responseStreamingSupported: false,
            inferenceTypesSupported: ['ON_DEMAND'],
            status: model.deprecated ? 'deprecated' : 'active',
            lastSyncedAt,
            metadata: {
                family: model.family,
                ...(model.maxInputTokens ? { maxInputTokens: model.maxInputTokens } : {}),
                ...(model.maxOutputTokens ? { maxOutputTokens: model.maxOutputTokens } : {}),
            },
        }),
    );

    logger.info('TwelveLabs models registered', { count: models.length });
    return models;
}
