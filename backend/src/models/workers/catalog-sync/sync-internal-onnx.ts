/**
 * Internal ONNX model discovery — the `media-embedding` catalog entries.
 *
 * Like the TwelveLabs sync, this is a static catalog rather than a live fetch: there is no
 * `/models` endpoint to call, because the models are ones this deployment installs for
 * itself. Every entry comes from the runtime table: an installed
 * `embed` Model whose home Deployment runs on `lambda-container`, with the vector width
 * from its package's reviewed `spec.embedding` (the Model descriptor's `catalog.embedding`).
 * That is the same contract the serving image reads, so the catalog and the artifact cannot
 * disagree about the dimension — a catalog claiming 384 dimensions against an artifact
 * producing something else corrupts an index rather than erroring.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { MediaEmbeddingSpec, ProviderModel } from '../../domain/models.js';
import type { HomeCatalogRow, RuntimeDescriptorClient } from '../../infra/runtime-descriptors.js';
import { runtimeDescriptors } from '../../infra/runtime-descriptors.js';

const logger = new Logger({ serviceName: 'catalog-sync-internal-onnx' });

/**
 * The media type the `onnx-inference` image's decoder accepts, and its per-request item
 * cap (`MAX_BATCH_ITEMS`). Properties of the serving image, not of a model.
 */
export const ONNX_INPUT_MEDIA = 'image/jpeg';
export const ONNX_MAX_BATCH = 256;

/** One embedding model's catalog entry. */
export interface OnnxCatalogEntry {
    modelId: string;
    displayName?: string;
    version: string;
    vectorDim: number;
    inputMedia: string;
    maxBatch: number;
}

/**
 * The entry for one runtime catalog row, or null when it is not an installed `embed`
 * model on `lambda-container`. A row that IS one but declares no usable `output_dim` is
 * refused with a log line: publishing it without a width would let an index be created
 * with a guessed dimension.
 */
export function onnxEntryFromRuntime(row: HomeCatalogRow): OnnxCatalogEntry | null {
    const descriptor = row.model.descriptor;
    if (!descriptor || descriptor.capability !== 'embed') return null;
    if (!row.homeDeployments.some((d) => d.driverId === 'lambda-container')) return null;
    const dim = descriptor.catalog.embedding?.output_dim;
    if (typeof dim !== 'number' || !Number.isInteger(dim) || dim <= 0) {
        logger.warn('Runtime embedding model declares no output_dim; not published', {
            providerModelId: row.providerModelId,
        });
        return null;
    }
    return {
        modelId: row.providerModelId,
        ...(descriptor.catalog.displayName ? { displayName: descriptor.catalog.displayName } : {}),
        version: row.model.desiredVersion,
        vectorDim: dim,
        inputMedia: ONNX_INPUT_MEDIA,
        maxBatch: ONNX_MAX_BATCH,
    };
}

export function onnxEntriesFromRuntime(rows: readonly HomeCatalogRow[]): OnnxCatalogEntry[] {
    return rows.map(onnxEntryFromRuntime).filter((e): e is OnnxCatalogEntry => e !== null);
}

/**
 * The runtime embedding entries (`location-index` Query, never a Scan). Empty when no
 * runtime table is wired; a read failure THROWS, so an outage never withdraws every model.
 */
export async function loadRuntimeOnnxEntries(
    client: RuntimeDescriptorClient | null = runtimeDescriptors(),
): Promise<OnnxCatalogEntry[]> {
    if (!client) {
        logger.info('No runtime table wired; no internal ONNX models published');
        return [];
    }
    return onnxEntriesFromRuntime(await client.listHomeCatalog());
}

/** Build the media-embedding contract terms from an entry. */
export function toMediaEmbeddingSpec(entry: OnnxCatalogEntry): MediaEmbeddingSpec {
    return {
        vectorDim: entry.vectorDim,
        inputMedia: entry.inputMedia,
        maxBatch: entry.maxBatch,
        modelVersion: entry.version,
    };
}

/**
 * Return the internal ONNX catalog for a tenant.
 *
 * `inputModalities` is `['image']` and `outputModalities` is `['embedding']`, which makes
 * the existing modality gate in `assertCanEmbed` admit an image item against these entries
 * without any special case. `responseStreamingSupported` is false and no async inference
 * type is declared — these functions are synchronous only, which is the whole reason the
 * inline media path exists.
 *
 * The transport is `internal-lambda`, so `provider-adapters` never tries to wrap these in
 * an OpenAI-compatible client.
 */
export function syncInternalOnnxModels(
    tenantId: string,
    entries: readonly OnnxCatalogEntry[],
): ProviderModel[] {
    if (entries.length === 0) {
        logger.info('No internal ONNX models published for this deployment', {
            reason: 'no installed runtime embedding model',
        });
        return [];
    }
    const now = new Date().toISOString();
    logger.info('Seeding internal ONNX media-embedding catalog', {
        count: entries.length,
        modelIds: entries.map((e) => e.modelId),
    });
    return entries.map((entry) => ({
        providerId: 'internal',
        tenantId,
        providerModelId: entry.modelId,
        modelName: entry.displayName ?? entry.modelId,
        providerName: 'Media Lake (Self-hosted)',
        // The function runs in the deployment's own region, and the catalog row is read in
        // the same account — so there is no cross-region case to express.
        region: '',
        inputModalities: ['image'],
        outputModalities: ['embedding'],
        responseStreamingSupported: false,
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active',
        lastSyncedAt: now,
        transport: 'internal-lambda',
        mediaEmbedding: toMediaEmbeddingSpec(entry),
    }));
}
