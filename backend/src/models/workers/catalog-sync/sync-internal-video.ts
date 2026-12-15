/**
 * Self-hosted video models in the catalog (Wan 2.2 and LTX-2 on the `diffusers-video-async`
 * profile).
 *
 * A row per installed `video` Model on `sagemaker-async`, under the `internal` provider and
 * keyed by its stable `providerModelId` (`huggingface/<repo>#<variant>`). Text and image in,
 * video out, so `deriveCapabilities` files it under `video`; `POST /models/generate/video`
 * serves it as a job (`runtime-video.ts`), priced on compute seconds at the instance's rate.
 */

import { Logger } from '@aws-lambda-powertools/logger';

import type { ProviderModel } from '../../domain/models.js';
import type {
    HomeCatalogRow,
    RuntimeDescriptorClient,
} from '../../infra/runtime-descriptors.js';
import { runtimeDescriptors } from '../../infra/runtime-descriptors.js';
import { selfHostedEntryFromRuntime, type ImageCatalogEntry } from './sync-internal-image.js';

const logger = new Logger({ serviceName: 'catalog-sync-internal-video' });

export function videoEntriesFromRuntime(rows: readonly HomeCatalogRow[]): ImageCatalogEntry[] {
    return rows
        .map((row) => selfHostedEntryFromRuntime(row, 'video'))
        .filter((e): e is ImageCatalogEntry => e !== null);
}

/** Empty without a runtime table; a read failure THROWS so an outage withdraws nothing. */
export async function loadRuntimeVideoEntries(
    client: RuntimeDescriptorClient | null = runtimeDescriptors(),
): Promise<ImageCatalogEntry[]> {
    if (!client) return [];
    return videoEntriesFromRuntime(await client.listHomeCatalog());
}

export function syncInternalVideoModels(
    tenantId: string,
    entries: readonly ImageCatalogEntry[],
): ProviderModel[] {
    if (entries.length === 0) return [];
    const now = new Date().toISOString();
    logger.info('Seeding internal video catalog', {
        count: entries.length,
        modelIds: entries.map((e) => e.modelId),
    });
    return entries.map((entry) => ({
        providerId: 'internal',
        tenantId,
        providerModelId: entry.modelId,
        modelName: entry.displayName ?? entry.modelId,
        providerName: entry.selfHosted.huggingface
            ? 'Hugging Face (self-hosted)'
            : 'Media Lake (Self-hosted)',
        region: '',
        inputModalities: ['text', 'image'],
        outputModalities: ['video'],
        responseStreamingSupported: false,
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active',
        lastSyncedAt: now,
        transport: 'internal-sagemaker',
        selfHosted: entry.selfHosted,
    }));
}
