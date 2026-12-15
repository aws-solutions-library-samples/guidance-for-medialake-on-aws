/**
 * Self-hosted image models in the catalog.
 *
 * Every row comes from the runtime table: an installed `image` Model with a home Deployment
 * on `sagemaker-async` (the `diffusers-async` profile). One row per installation, under the
 * `internal` provider, keyed by the Model's `providerModelId`
 * (`huggingface/<repo>#<variant>`). That ID names no profile, driver, location or commit,
 * so an upgrade or a new Deployment changes the row's `selfHosted` facts and never its
 * identity: tenant allowlists, aliases and pipeline references keep resolving.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';

import { SingleHomeRouteChooser } from '../../application/route-chooser.js';
import type { ProviderModel, SelfHostedSpec } from '../../domain/models.js';
import { billingFromTarget, type InternalBilling } from '../../infra/compute-pricing.js';
import type { HomeCatalogRow, RuntimeDescriptorClient } from '../../infra/runtime-descriptors.js';
import { runtimeDescriptors } from '../../infra/runtime-descriptors.js';

const logger = new Logger({ serviceName: 'catalog-sync-internal-image' });

const TRUST = new Set(['tested', 'reviewed', 'unreviewed']);
const chooser = new SingleHomeRouteChooser();

/** One self-hosted image model's catalog entry. */
export interface ImageCatalogEntry {
    modelId: string;
    displayName?: string;
    version: string;
    selfHosted: SelfHostedSpec;
    /** The routable home Deployment's billing facts; absent until one is `ready`. */
    billing?: InternalBilling;
}

/** The entry for one runtime row, or null when it is not an installed self-hosted image model. */
export function imageEntryFromRuntime(row: HomeCatalogRow): ImageCatalogEntry | null {
    return selfHostedEntryFromRuntime(row, 'image');
}

/**
 * A self-hosted Model on `sagemaker-async` of one capability (`image` for diffusers-async,
 * `video` for diffusers-video-async,
 * `embed` for tei-async): its catalog identity, trust, source and billing facts.
 */
export function selfHostedEntryFromRuntime(
    row: HomeCatalogRow,
    capability: 'image' | 'video' | 'embed' | 'text' | 'segment' | 'upscale',
): ImageCatalogEntry | null {
    const descriptor = row.model.descriptor;
    if (!descriptor || descriptor.capability !== capability) return null;
    if (!row.homeDeployments.some((d) => d.driverId === 'sagemaker-async')) return null;
    const { catalog } = descriptor;
    const source = catalog.source;
    if (source && source.revision !== row.model.desiredVersion) {
        // The descriptor and the Model disagree about what is served: a wiring fault.
        logger.warn('Runtime model descriptor names another commit; not published', {
            providerModelId: row.providerModelId,
            revision: source.revision,
            desiredVersion: row.model.desiredVersion,
        });
        return null;
    }
    const [routable] = chooser.candidates({
        view: { model: row.model, deployments: row.homeDeployments },
        idempotencyKey: 'catalog-sync',
        attempt: 0,
    });
    const billing = routable?.targetDescriptor
        ? billingFromTarget(routable.targetDescriptor)
        : undefined;
    const trust =
        catalog.trust && TRUST.has(catalog.trust)
            ? (catalog.trust as SelfHostedSpec['trust'])
            : null;
    return {
        modelId: row.providerModelId,
        ...(catalog.displayName ? { displayName: catalog.displayName } : {}),
        version: row.model.desiredVersion,
        selfHosted: {
            version: row.model.desiredVersion,
            trust,
            trustEvidence: catalog.trustEvidence,
            locations: [...row.locations],
            profile: source?.profile ?? null,
            ...(source
                ? {
                      huggingface: {
                          repo: source.repo,
                          revision: source.revision,
                          variant: source.variant,
                          adminImport: source.adminImport,
                          gated: source.gated,
                      },
                  }
                : {}),
        },
        ...(billing ? { billing } : {}),
    };
}

export function imageEntriesFromRuntime(rows: readonly HomeCatalogRow[]): ImageCatalogEntry[] {
    return rows.map(imageEntryFromRuntime).filter((e): e is ImageCatalogEntry => e !== null);
}

/**
 * The self-hosted image entries (`location-index` Query, never a Scan). Empty when no
 * runtime table is wired; a read failure THROWS, so an outage never withdraws every model.
 */
export async function loadRuntimeImageEntries(
    client: RuntimeDescriptorClient | null = runtimeDescriptors(),
): Promise<ImageCatalogEntry[]> {
    if (!client) {
        logger.info('No runtime table wired; no internal image models published');
        return [];
    }
    return imageEntriesFromRuntime(await client.listHomeCatalog());
}

/**
 * The catalog rows. Text in and image out, plus image in for image-to-image (the profile
 * serves both), so `deriveCapabilities` files them under `image`. The transport is
 * `internal-sagemaker`: the async-job worker runs them on the SageMaker async driver.
 */
export function syncInternalImageModels(
    tenantId: string,
    entries: readonly ImageCatalogEntry[],
): ProviderModel[] {
    if (entries.length === 0) return [];
    const now = new Date().toISOString();
    logger.info('Seeding internal image catalog', {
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
        outputModalities: ['image'],
        responseStreamingSupported: false,
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active',
        lastSyncedAt: now,
        transport: 'internal-sagemaker',
        selfHosted: entry.selfHosted,
    }));
}
