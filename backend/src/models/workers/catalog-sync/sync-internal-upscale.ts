/**
 * Self-hosted upscaling models in the catalog (SeedVR2 3B and 7B on the `seedvr-async` profile).
 *
 * A row per installed `upscale` Model on `sagemaker-async`, under the `internal` provider and
 * keyed by its stable `providerModelId`. Video and image in, video and image out, and an
 * `upscale` spec whose presence IS the capability (`deriveCapabilities`): an enlarged clip is no
 * modality pair any provider lists. `POST /models/upscale` serves it as a job
 * (`runtime-upscale.ts`), priced on compute seconds at the instance's rate.
 */

import { Logger } from '@aws-lambda-powertools/logger';

import type { ProviderModel, UpscaleSpec } from '../../domain/models.js';
import { SEEDVR_ASYNC_PROFILE, UPSCALE_TASKS } from '../../infra/profiles/seedvr-async.js';
import type { HomeCatalogRow, RuntimeDescriptorClient } from '../../infra/runtime-descriptors.js';
import { runtimeDescriptors } from '../../infra/runtime-descriptors.js';
import { selfHostedEntryFromRuntime, type ImageCatalogEntry } from './sync-internal-image.js';

const logger = new Logger({ serviceName: 'catalog-sync-internal-upscale' });

export interface UpscaleCatalogEntry extends ImageCatalogEntry {
    upscale: UpscaleSpec;
}

/** The entry, or null when the row is not a seedvr-async model with an upscale contract. */
export function upscaleEntryFromRuntime(row: HomeCatalogRow): UpscaleCatalogEntry | null {
    const descriptor = row.model.descriptor;
    if (!descriptor || descriptor.catalog.source?.profile !== SEEDVR_ASYNC_PROFILE) return null;
    const entry = selfHostedEntryFromRuntime(row, 'upscale');
    if (!entry) return null;
    const contract = descriptor.catalog.upscale ?? {};
    const tasks = Array.isArray(contract.tasks)
        ? contract.tasks.filter((t): t is UpscaleSpec['tasks'][number] =>
              (UPSCALE_TASKS as readonly unknown[]).includes(t),
          )
        : [];
    const maxFrames = contract.max_frames;
    const maxScale = contract.max_scale;
    if (
        contract.family !== 'seedvr2' ||
        tasks.length === 0 ||
        typeof maxFrames !== 'number' ||
        !Number.isInteger(maxFrames) ||
        maxFrames <= 0 ||
        typeof maxScale !== 'number' ||
        !Number.isInteger(maxScale) ||
        maxScale <= 0
    ) {
        logger.warn('Runtime upscale model declares no usable contract; not published', {
            providerModelId: row.providerModelId,
        });
        return null;
    }
    return {
        ...entry,
        upscale: {
            family: 'seedvr2',
            tasks,
            maxFrames,
            maxScale,
            modelVersion: row.model.desiredVersion,
        },
    };
}

export function upscaleEntriesFromRuntime(rows: readonly HomeCatalogRow[]): UpscaleCatalogEntry[] {
    return rows.map(upscaleEntryFromRuntime).filter((e): e is UpscaleCatalogEntry => e !== null);
}

/** Empty without a runtime table; a read failure THROWS so an outage withdraws nothing. */
export async function loadRuntimeUpscaleEntries(
    client: RuntimeDescriptorClient | null = runtimeDescriptors(),
): Promise<UpscaleCatalogEntry[]> {
    if (!client) return [];
    return upscaleEntriesFromRuntime(await client.listHomeCatalog());
}

export function syncInternalUpscaleModels(
    tenantId: string,
    entries: readonly UpscaleCatalogEntry[],
): ProviderModel[] {
    if (entries.length === 0) return [];
    const now = new Date().toISOString();
    logger.info('Seeding internal upscale catalog', {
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
        inputModalities: ['video', 'image'],
        outputModalities: ['video', 'image'],
        responseStreamingSupported: false,
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active',
        lastSyncedAt: now,
        transport: 'internal-sagemaker',
        metadata: { invocationMode: 'async' },
        upscale: entry.upscale,
        selfHosted: entry.selfHosted,
    }));
}
