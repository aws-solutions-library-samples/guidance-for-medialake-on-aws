/**
 * Catalog Sync Worker — EventBridge scheduled Lambda entry point.
 *
 * Runs nightly at 03:00 UTC. For each active provider with
 * autoSyncModels: true, discovers models from the provider API,
 * upserts raw provider model records, detects status changes,
 * and publishes domain events.
 *
 * Error isolation: one provider failure does not stop others.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { Tracer } from '@aws-lambda-powertools/tracer';
import { Metrics } from '@aws-lambda-powertools/metrics';
import { MODELS_METRICS_NAMESPACE } from '../../infra/metrics.js';
import middy from '@middy/core';
import type { ScheduledEvent, Context } from 'aws-lambda';
import { backgroundMiddleware } from '@medialake/utilities';
import {
    listProviders,
    listCompleteProviderModels,
    putProviderModel,
    updateProviderModelStatus,
    updateProviderSyncStatus,
    getProvider,
    updateProvider,
} from '../../infra/catalog-repository.js';
import { seedBuiltInAliases } from './builtin-aliases.js';
import { recheckAliasesAfterSync } from './alias-recheck.js';
import { publishEvent, publishEvents } from '../../infra/event-publisher.js';
import { deleteCollectionResources, markStale, runPrepare } from '../../application/library-resources.js';
import { syncBedrockModels } from './sync-bedrock.js';
import { syncFireworksModels } from './sync-fireworks.js';
import { syncMetaModels } from './sync-meta.js';
import { syncTwelveLabsModels } from './sync-twelvelabs.js';
import { syncElevenLabsModels } from './sync-elevenlabs.js';
import { syncAudioShakeModels } from './sync-audioshake.js';
import { loadRuntimeAudioEntries, syncInternalAudioModels } from './sync-internal-audio.js';
import { loadRuntimeOnnxEntries, syncInternalOnnxModels } from './sync-internal-onnx.js';
import { loadRuntimeImageEntries, syncInternalImageModels } from './sync-internal-image.js';
import { loadRuntimeVideoEntries, syncInternalVideoModels } from './sync-internal-video.js';
import { loadRuntimeVisionEntries, syncInternalVisionModels } from './sync-internal-vision.js';
import { loadRuntimeSegmentEntries, syncInternalSegmentModels } from './sync-internal-segment.js';
import { loadRuntimeUpscaleEntries, syncInternalUpscaleModels } from './sync-internal-upscale.js';
import {
    loadRuntimeTextGenerateEntries,
    syncInternalTextGenerateModels,
} from './sync-internal-text-generate.js';
import {
    loadRuntimeTextEmbedEntries,
    syncInternalTextEmbedModels,
} from './sync-internal-text-embed.js';
import { runtimeDescriptors } from '../../infra/runtime-descriptors.js';
import { syncFalModels } from './sync-fal.js';
import { syncHiggsfieldModels } from './sync-higgsfield.js';
import { syncHuggingFaceModels } from './sync-huggingface.js';
import { checkHuggingFaceToken } from '../../application/huggingface-token-check.js';
import { DEFAULT_HUGGINGFACE_CONFIG } from '../../domain/huggingface.js';
import { detectDeprecations } from './deprecation-detector.js';
import { applyInfraPricing, applyProviderPricing } from './sync-pricing.js';
import { resolveProviderCredentials } from '../../infra/integration-client.js';
import type { Provider, ProviderModel, ProviderType } from '../../domain/models.js';

const logger = new Logger({ serviceName: 'catalog-sync' });
const tracer = new Tracer({ serviceName: 'catalog-sync' });
const metrics = new Metrics({
    namespace: MODELS_METRICS_NAMESPACE,
    serviceName: 'catalog-sync',
});

/**
 * The default tenant ID used for the nightly system-level sync.
 * In a multi-tenant setup this would iterate over all tenants;
 * for V1 we use a single system tenant from env.
 */
const SYSTEM_TENANT_ID = process.env.SYSTEM_TENANT_ID ?? 'default';

/**
 * Re-run the Hugging Face token check and store its outcome.
 *
 * A Hub that cannot be asked changes nothing: the last outcome stays. A failed check is
 * recorded and logged but does not stop the sync, which reads only public Hub metadata;
 * invocation refuses on its own with PROVIDER_AUTH_FAILED.
 */
async function recordHuggingFaceTokenCheck(provider: Provider): Promise<void> {
    const settings = { ...DEFAULT_HUGGINGFACE_CONFIG, ...(provider.config.huggingface ?? {}) };
    const outcome = await checkHuggingFaceToken(provider.credentialRef, provider.tenantId, settings);
    if (outcome.kind !== 'checked') {
        logger.warn('Hugging Face token check could not run; keeping the last outcome', {
            providerId: provider.providerId,
            reason: outcome.reason,
        });
        return;
    }
    if (!outcome.check.ok) {
        logger.warn('Hugging Face token check failed', {
            providerId: provider.providerId,
            reason: outcome.check.reason,
        });
    }
    await updateProvider(provider.tenantId, provider.providerId, {
        config: { ...provider.config, huggingface: { ...settings, tokenCheck: outcome.check } },
    });
}

/**
 * Fetch models from the appropriate provider API.
 */
async function fetchProviderModels(
    provider: Provider,
): Promise<{
    models: ProviderModel[];
    apiKey?: string;
    rawEntries?: unknown[];
    /** Rows removed because the allowlist changed: these bypass the removal guard. */
    allowlistRemoved?: Set<string>;
}> {
    switch (provider.type) {
        case 'bedrock':
            // IAM-authenticated: the Lambda's own identity signs both the model list
            // and the Price List call, so there is no key to carry.
            return {
                models: await syncBedrockModels(provider.tenantId, provider.config.region),
            };
        case 'fireworks': {
            // Resolve actual API key from Integration Service via credentialRef
            const resolved = await resolveProviderCredentials(
                provider.credentialRef,
                provider.tenantId,
            );
            if (!resolved.credentials.apiKey) {
                throw new Error(
                    `No API key found for Fireworks provider '${provider.providerId}'`,
                );
            }
            const fireworks = await syncFireworksModels(
                provider.tenantId,
                resolved.credentials.apiKey,
            );
            return {
                models: fireworks.models,
                // The same payload the pricing step interprets, so it does not fetch
                // a response that is known to carry no prices twice per sync.
                rawEntries: fireworks.rawEntries,
                // Returned so the pricing step can call the same API with the same
                // credential. Resolving it twice would double the calls to the
                // Integration Service for one sync, and the two halves could then
                // disagree about which credential they used.
                apiKey: resolved.credentials.apiKey,
            };
        }
        case 'meta': {
            const resolved = await resolveProviderCredentials(
                provider.credentialRef,
                provider.tenantId,
            );
            if (!resolved.credentials.apiKey) {
                throw new Error(`No API key found for Meta provider '${provider.providerId}'`);
            }
            const meta = await syncMetaModels(provider.tenantId, resolved.credentials.apiKey);
            return {
                models: meta.models,
                // Carried so the pricing step interprets the SAME payload rather than
                // fetching a response that is known to hold no prices. Meta's rates are
                // seeded (see domain/price-seed.ts); the day it publishes a rate field on
                // this payload, they resolve from it with no deploy.
                rawEntries: meta.rawEntries,
                apiKey: resolved.credentials.apiKey,
            };
        }
        case 'fal': {
            const resolved = await resolveProviderCredentials(
                provider.credentialRef,
                provider.tenantId,
            );
            if (!resolved.credentials.apiKey) {
                throw new Error(
                    `No API key found for fal provider '${provider.providerId}'`,
                );
            }
            return {
                models: await syncFalModels(provider.tenantId, resolved.credentials.apiKey),
                apiKey: resolved.credentials.apiKey,
            };
        }
        case 'twelvelabs': {
            const resolved = await resolveProviderCredentials(
                provider.credentialRef,
                provider.tenantId,
            );
            if (!resolved.credentials.apiKey) {
                throw new Error(
                    `No API key found for TwelveLabs provider '${provider.providerId}'`,
                );
            }
            return {
                models: await syncTwelveLabsModels(
                    provider.tenantId,
                    resolved.credentials.apiKey,
                ),
                apiKey: resolved.credentials.apiKey,
            };
        }
        case 'higgsfield': {
            // Higgsfield publishes no list-models API, so the catalog is curated
            // (see sync-higgsfield.ts). The credential is still resolved so the
            // pricing step can carry it and a future live-discovery switch needs no
            // change here — but a missing/unresolvable key is NOT fatal, unlike the
            // fetch-based providers above: a curated catalog syncs without one, and a
            // deployment may register the provider before its key lands.
            let higgsfieldApiKey: string | undefined;
            try {
                const resolved = await resolveProviderCredentials(
                    provider.credentialRef,
                    provider.tenantId,
                );
                higgsfieldApiKey = resolved.credentials.apiKey;
            } catch (error) {
                logger.info('Higgsfield credential not resolved; syncing curated catalog anyway', {
                    providerId: provider.providerId,
                    error: error instanceof Error ? error.message : String(error),
                });
            }
            return {
                models: await syncHiggsfieldModels(provider.tenantId, higgsfieldApiKey),
                apiKey: higgsfieldApiKey,
            };
        }
        case 'elevenlabs': {
            const resolved = await resolveProviderCredentials(
                provider.credentialRef,
                provider.tenantId,
            );
            if (!resolved.credentials.apiKey) {
                throw new Error(
                    `No API key found for ElevenLabs provider '${provider.providerId}'`,
                );
            }
            return {
                models: await syncElevenLabsModels(
                    provider.tenantId,
                    resolved.credentials.apiKey,
                    // A data-residency host (api.eu.residency.…) is carried on the
                    // credential's endpoint; the sync verifies the key against the
                    // same host the invocation path will use.
                    resolved.credentials.endpoint,
                ),
                apiKey: resolved.credentials.apiKey,
            };
        }
        case 'audioshake': {
            const resolved = await resolveProviderCredentials(
                provider.credentialRef,
                provider.tenantId,
            );
            if (!resolved.credentials.apiKey) {
                throw new Error(
                    `No API key found for AudioShake provider '${provider.providerId}'`,
                );
            }
            return {
                models: await syncAudioShakeModels(
                    provider.tenantId,
                    resolved.credentials.apiKey,
                    // An endpoint override rides on the credential, as for ElevenLabs;
                    // the transport refuses one that is not https:// before the key
                    // is sent.
                    resolved.credentials.endpoint,
                ),
                // Carried for symmetry with the other keyed providers. AudioShake has
                // no rate API, so the pricing step uses operator overrides only.
                apiKey: resolved.credentials.apiKey,
            };
        }
        case 'huggingface': {
            // The token check runs first and is recorded on the provider, so the card
            // shows a revoked or downgraded token after the next nightly sync.
            await recordHuggingFaceTokenCheck(provider);
            const existing = await listCompleteProviderModels(provider.tenantId, 'huggingface');
            const hf = await syncHuggingFaceModels(provider, existing);
            return { models: hf.models, allowlistRemoved: hf.allowlistRemoved };
        }
        case 'internal':
            // No credential resolution: the inference functions live in this
            // account and are invoked with the service's own role. A credentialRef
            // requirement here would make the platform's own models need an
            // Integration Service entry to be discoverable.
            //
            // Wrapped in `{ models }` like every other branch. Returning the bare array
            // left the caller's `const { models } = await fetchProviderModels(...)`
            // destructuring `undefined`, so internal ONNX models silently never synced.
            // The compiler catches this (TS2741) — it was masked because `invoke.ts` in
            // the same package had a merge-damaged syntax error, and tsc stops at parse.
            //
            // Both internal registries are seeded from the one `internal` provider:
            // ONNX embedding models and audio-analysis models are the same kind of
            // thing (published by this deployment to itself) with different declared
            // contracts, and splitting them across two providers would make a
            // deployment need two provider rows to serve one account's own models.
            return {
                models: [
                    // Both from the runtime table: installed models only.
                    ...syncInternalOnnxModels(provider.tenantId, await loadRuntimeOnnxEntries()),
                    ...syncInternalAudioModels(provider.tenantId, await loadRuntimeAudioEntries()),
                    // Self-hosted image models (Hub imports on diffusers-async).
                    ...syncInternalImageModels(provider.tenantId, await loadRuntimeImageEntries()),
                    // Self-hosted video models (Hub imports on diffusers-video-async).
                    ...syncInternalVideoModels(provider.tenantId, await loadRuntimeVideoEntries()),
                    // Self-hosted text embeddings (tei-async).
                    ...syncInternalTextEmbedModels(
                        provider.tenantId,
                        await loadRuntimeTextEmbedEntries(),
                    ),
                    // Self-hosted vision (onnx-vision-lambda).
                    ...syncInternalVisionModels(provider.tenantId, await loadRuntimeVisionEntries()),
                    ...syncInternalTextGenerateModels(
                        provider.tenantId,
                        await loadRuntimeTextGenerateEntries(),
                    ),
                    // Self-hosted segmentation (SAM 3 on sam-async).
                    ...syncInternalSegmentModels(
                        provider.tenantId,
                        await loadRuntimeSegmentEntries(),
                    ),
                    // Self-hosted upscaling (SeedVR2 on seedvr-async).
                    ...syncInternalUpscaleModels(
                        provider.tenantId,
                        await loadRuntimeUpscaleEntries(),
                    ),
                ],
            };
        case 'aws-transcribe':
            // No catalog to enumerate: the single `batch` row is authored by the seeder.
            // Returned as "discovered" so the sync does not mark it removed, and so the
            // pricing step below runs for it — it was the reason Transcribe jobs
            // recorded PRICING_UNAVAILABLE.
            return {
                models: await listCompleteProviderModels(provider.tenantId, provider.providerId),
            };
        default:
            logger.info('Skipping unsupported provider type for auto-sync', {
                providerId: provider.providerId,
                type: provider.type,
            });
            return { models: [] };
    }
}

/**
 * Upsert discovered models into the catalog and return counts.
 */
async function upsertModels(
    existingModels: ProviderModel[],
    discoveredModels: ProviderModel[],
): Promise<{ added: number; updated: number }> {
    const existingMap = new Map(
        existingModels.map((m) => [m.providerModelId, m]),
    );

    let added = 0;
    let updated = 0;

    for (const model of discoveredModels) {
        const existing = existingMap.get(model.providerModelId);
        if (!existing) {
            await putProviderModel(model);
            added++;
        } else if (hasChanges(existing, model)) {
            await putProviderModel(withOwnedFieldsPreserved(existing, model));
            updated++;
        }
    }

    return { added, updated };
}

/**
 * Fields another writer owns on a provider-model row. A metadata re-put must carry
 * the stored value across, or the full-item `Put` erases it.
 *
 * `pricing` is written only by the change-only pricing step (`sync-pricing.ts`),
 * which compares against the stored rate. Dropping it here left the model unpriced
 * whenever that night's rate resolution failed, and made the next successful one
 * look like a price move that appends history.
 */
const SYNC_PRESERVED_FIELDS = ['pricing'] as const satisfies readonly (keyof ProviderModel)[];

/** The discovered row with every field another writer owns taken from the stored row. */
export function withOwnedFieldsPreserved(
    existing: ProviderModel,
    discovered: ProviderModel,
): ProviderModel {
    const merged: ProviderModel = { ...discovered };
    for (const field of SYNC_PRESERVED_FIELDS) {
        if (existing[field] !== undefined) {
            (merged as unknown as Record<string, unknown>)[field] = existing[field];
        }
    }
    return merged;
}

/**
 * Raised when a successful discovery would remove so much of the stored catalog
 * that it is more likely a broken listing than a real withdrawal.
 *
 * Providers answer 2xx with an empty or reshaped body on schema drift, a
 * permission change or a degraded backend. Treating that as authoritative marked
 * the whole visible catalog `removed`, failing every alias that pointed at it.
 * The sync stops before any write, so the stored catalog is left exactly as it was.
 */
export class CatalogRemovalGuardError extends Error {
    constructor(
        readonly providerId: string,
        readonly reason: 'empty_discovery' | 'removal_fraction',
        readonly existingCount: number,
        readonly removalCount: number,
    ) {
        super(
            reason === 'empty_discovery'
                ? `Refusing to sync provider '${providerId}': discovery returned no models ` +
                      `while ${existingCount} are stored`
                : `Refusing to sync provider '${providerId}': discovery would remove ` +
                      `${removalCount} of ${existingCount} active models`,
        );
        this.name = 'CatalogRemovalGuardError';
    }
}

/** Below this many active rows the fraction guard does not apply; one removal of 3 is normal. */
export const REMOVAL_GUARD_MIN_ACTIVE = 10;
/** Largest fraction of active rows one sync may remove. */
export const REMOVAL_GUARD_MAX_FRACTION = 0.5;

/**
 * Refuse a discovery that empties or mostly empties the stored catalog.
 *
 * @throws {CatalogRemovalGuardError}
 */
export function assertRemovalWithinBounds(
    providerId: string,
    existingModels: ProviderModel[],
    discoveredModels: ProviderModel[],
): void {
    const live = existingModels.filter((m) => m.status !== 'removed');
    if (discoveredModels.length === 0 && live.length > 0) {
        throw new CatalogRemovalGuardError(providerId, 'empty_discovery', live.length, live.length);
    }
    const discoveredIds = new Set(discoveredModels.map((m) => m.providerModelId));
    const active = existingModels.filter((m) => m.status === 'active');
    const removals = active.filter((m) => !discoveredIds.has(m.providerModelId)).length;
    if (
        active.length >= REMOVAL_GUARD_MIN_ACTIVE &&
        removals / active.length > REMOVAL_GUARD_MAX_FRACTION
    ) {
        throw new CatalogRemovalGuardError(providerId, 'removal_fraction', active.length, removals);
    }
}

/**
 * Where a provider type's catalog comes from, which decides how far one sync's
 * removals are trusted.
 *
 * - `live_api`: listed by the provider's API at sync time. A degraded or reshaped
 *   response looks like a mass withdrawal, so removals are bounded.
 * - `deterministic`: curated in this repository or derived from this deployment's
 *   registry (or, for Transcribe, read back from the catalog itself). The list is
 *   the intent, so its removals are applied as they are.
 * - `none`: nothing is discovered for the type; nothing is removed.
 */
export type CatalogSource = 'live_api' | 'deterministic' | 'none';

const CATALOG_SOURCE: Record<ProviderType, CatalogSource> = {
    bedrock: 'live_api',
    fireworks: 'live_api',
    fal: 'live_api',
    meta: 'live_api',
    elevenlabs: 'live_api',
    audioshake: 'live_api',
    // Hub listing per allowed downstream and task.
    huggingface: 'live_api',
    // Static catalog: TwelveLabs publishes no model-listing route.
    twelvelabs: 'deterministic',
    // Curated: Higgsfield publishes no list-models API.
    higgsfield: 'deterministic',
    // Rendered from this deployment's own registries.
    internal: 'deterministic',
    // Reads back the seeded row; can never drop one.
    'aws-transcribe': 'deterministic',
    custom: 'none',
};

export function catalogSourceFor(type: string): CatalogSource {
    return CATALOG_SOURCE[type as ProviderType] ?? 'none';
}

/**
 * The catalog namespace a provider's models are stored under: its type.
 *
 * `CreateProviderSchema` makes a provider's id equal its type, and every
 * discovering adapter (`sync-*.ts`) stamps its models with that type.
 *
 * @throws {Error} when discovery stamped models with another id: the upsert
 *   writes under the stamped id and the reconcile reads this one, so continuing
 *   would mark every stored row removed.
 */
export function catalogProviderIdFor(provider: Provider, discovered: ProviderModel[]): string {
    const expected = provider.type;
    const stray = discovered.find((m) => m.providerId !== expected);
    if (stray) {
        throw new Error(
            `Provider '${provider.providerId}' (${provider.type}) discovered a model under ` +
                `'${stray.providerId}', expected '${expected}'`,
        );
    }
    return expected;
}

/**
 * Check if a discovered model has meaningful changes vs the existing record.
 *
 * `status` is compared because Bedrock's lifecycle flag flows into it: a model
 * the provider has since marked LEGACY arrives as `deprecated`, and without
 * this the stored record stayed `active` forever and kept advertising a model
 * that can no longer be invoked.
 */
/**
 * Fields a re-sync must NOT treat as a change.
 *
 * `lastSyncedAt` moves every run, so comparing it would rewrite every row on every
 * sync. `pricing` is owned by the change-only pricing step below, and `metadata`
 * can carry a copy of it — comparing either would let a metadata sync fight the
 * pricing sync over the same row.
 */
const CHANGE_EXEMPT_FIELDS = new Set<keyof ProviderModel>([
    'lastSyncedAt',
    'pricing',
    'metadata',
]);

/**
 * Check if a discovered model has meaningful changes vs the existing record.
 *
 * Compares every field the discovery step produces except the exempt ones, rather
 * than a hand-written list. The list version silently dropped `trainsOnInput`: rows
 * synced before that field existed matched on name, modalities, status and streaming,
 * so no write happened and the flag never landed — leaving the policy gate with
 * nothing to refuse on for exactly the tenants who already had a Meta catalog. A
 * fresh deployment would have looked correct, because a missing row takes the `added`
 * path and writes the whole object.
 *
 * The failure mode of a subset comparison is that it is silent, and it recurs for
 * every field anyone adds later. Deriving the key set from the discovered object
 * inverts that: a new field is compared by default, and anything deliberately
 * excluded has to be named above.
 */
export function hasChanges(existing: ProviderModel, discovered: ProviderModel): boolean {
    const keys = new Set<string>([...Object.keys(existing), ...Object.keys(discovered)]);
    for (const key of keys) {
        if (CHANGE_EXEMPT_FIELDS.has(key as keyof ProviderModel)) continue;
        // Structural compare: several of these are arrays, and `undefined` vs a
        // missing key must read as equal so an absent optional is not a change.
        const a = (existing as unknown as Record<string, unknown>)[key];
        const b = (discovered as unknown as Record<string, unknown>)[key];
        if (a === undefined && b === undefined) continue;
        if (JSON.stringify(a) !== JSON.stringify(b)) return true;
    }
    return false;
}

/**
 * Sync a single provider: fetch models, upsert, detect deprecations, publish events.
 */
export async function syncProvider(provider: Provider): Promise<void> {
    const tenantId = provider.tenantId;
    const providerId = provider.providerId;

    logger.info('Starting provider sync', { providerId, type: provider.type });

    // 1. Fetch current models from provider API
    const {
        models: discoveredModels,
        apiKey,
        rawEntries,
        allowlistRemoved,
    } = await fetchProviderModels(provider);

    // The catalog namespace the models are actually STORED under. Discovery stamps each
    // model with its adapter id ('fal', 'bedrock', ...), which is what invocation dispatch
    // switches on, and that can differ from this provider RECORD's id: a provider created
    // as `fal-ai` still discovers models as `fal`. Reading existing models and writing
    // pricing under the record id then misses every row — measured: 1,502 fal models
    // stored under `fal`, 406 prices written to orphan `fal-ai` rows that carried nothing
    // but `pricing`, and `/models/selectable` 500ing when it read one.
    //
    // Resolved from the provider TYPE, not from the first discovered row: an empty
    // discovery has no first row, and falling back to the record id read the wrong
    // (empty) namespace, so the removal guard below saw nothing stored and let the
    // real catalog through unguarded.
    const catalogProviderId = catalogProviderIdFor(provider, discoveredModels);
    const source = catalogSourceFor(provider.type);

    // 2. Get existing models from catalog. Complete or nothing: every step below
    // reconciles against this set, and a truncated one re-puts rows past the cut as
    // "new" (dropping their pricing) and never removes rows the provider withdrew.
    const existingModels = await listCompleteProviderModels(tenantId, catalogProviderId);

    // 2b. Refuse an empty or mostly-empty discovery before any write — for a live
    // provider API only. That is the source that can answer 2xx with a broken body;
    // a curated or registry-derived catalog is this deployment's own code, so a model
    // missing from it was removed on purpose and its removal must go through.
    if (source === 'live_api') {
        // Rows that left an administrator's allowlist are removed on purpose; only
        // listing-driven removals are bounded.
        const guarded = allowlistRemoved
            ? existingModels.filter((m) => !allowlistRemoved.has(m.providerModelId))
            : existingModels;
        assertRemovalWithinBounds(providerId, guarded, discoveredModels);
    }

    // 3. Upsert discovered models
    const { added, updated } = await upsertModels(existingModels, discoveredModels);

    // 3b. Fetch + persist pricing for EVERY provider, from that provider's own API
    // (change-only: writes only when a rate moves). This ran for Bedrock alone, so
    // fal and Fireworks models were discovered and then left permanently unpriced —
    // every invocation against them reported an unknown cost no rate could satisfy.
    const region = provider.config.region || process.env.AWS_REGION || 'us-east-1';
    const pricingResult = await applyProviderPricing(
        provider,
        region,
        existingModels,
        discoveredModels,
        apiKey,
        rawEntries,
    );

    // 4. Detect deprecations / removals
    const result = detectDeprecations(
        tenantId,
        providerId,
        existingModels,
        discoveredModels,
        added,
        updated,
    );

    // 5. Update removed models in DynamoDB. A type with no discovery returns no
    // models because nothing was asked, not because the provider withdrew any, so
    // it removes nothing.
    const discoveredIds = new Set(discoveredModels.map((m) => m.providerModelId));
    for (const existing of source === 'none' ? [] : existingModels) {
        if (!discoveredIds.has(existing.providerModelId) && existing.status === 'active') {
            await updateProviderModelStatus(
                tenantId,
                catalogProviderId,
                existing.providerModelId,
                'removed',
            );
        }
    }

    // 6. Update provider sync timestamp
    await updateProviderSyncStatus(tenantId, providerId, discoveredModels.length);

    // 6a. Built-in aliases: seeded against the tenant's Bedrock catalog. Run on
    // every Bedrock sync, not only the first: the seeder is idempotent, and a model
    // that appears later is what turns a not-ready alias ready.
    if (provider.type === 'bedrock') {
        try {
            await seedBuiltInAliases(tenantId, catalogProviderId as ProviderType, region, discoveredModels);
        } catch (error) {
            // Never fails the sync: the catalog is written; the aliases are retried next run.
            logger.error('Built-in alias seeding failed', {
                tenantId,
                providerId,
                error: error instanceof Error ? error.message : String(error),
            });
        }
    }

    // 7. Publish all events (ModelStatusChanged + CatalogSynced)
    await publishEvents(result.events);

    // 7a. Aliases that route to a model this sync changed are re-checked against
    // their followers and the owners told what became cannot_run.
    const changedModelIds = new Set(
        result.events
            .filter((e) => e.detailType === 'ModelStatusChanged')
            .map((e) => (e as { modelId: string }).modelId),
    );
    if (changedModelIds.size) {
        try {
            await recheckAliasesAfterSync(tenantId, changedModelIds);
        } catch (error) {
            logger.error('Alias re-check after sync failed', {
                providerId,
                error: error instanceof Error ? error.message : String(error),
            });
        }
    }

    logger.info('Provider sync completed', {
        providerId,
        added: result.added,
        updated: result.updated,
        removed: result.removed,
        modelsDiscovered: discoveredModels.length,
        pricingChanged: pricingResult.changed,
        // Coverage, logged per sync: a provider API that stops publishing prices is
        // visible as a jump here rather than as a shortfall in a cost report later.
        modelsUnpriced: pricingResult.unpriced,
    });
}

/** Provider types synced nightly for their RATE only — nothing to discover. */
const PRICE_ONLY_TYPES = new Set<string>(['aws-transcribe']);

/**
 * Lambda handler — triggered by:
 *   - EventBridge Scheduler (cron 03:00 UTC) — nightly full sync
 *   - ProviderCreated events — immediate discovery on onboarding
 *   - Direct invocation from the API (`POST /providers/{id}/sync`) with a
 *     ManualSyncRequested payload — user-requested sync of ONE provider.
 */
/** The runtime deploy worker's audit event for a Deployment status transition. */
export const RUNTIME_DEPLOYMENT_EVENT = 'ModelDeploymentStatusChanged';

const lambdaHandler = async (_event: ScheduledEvent | Record<string, unknown>, _context: Context): Promise<void> => {
    // A buffered subscription (EventBridge → SQS → here) delivers a batch of records
    // whose bodies are the EventBridge events; each is handled as if it arrived
    // directly. A record that throws fails the whole batch, which SQS redelivers;
    // the buffered consumers below (library prepare, collection events) are
    // idempotent, so a redelivery is harmless.
    const records = (_event as { Records?: { body?: string }[] }).Records;
    if (Array.isArray(records)) {
        for (const record of records) {
            if (!record.body) continue;
            await lambdaHandler(JSON.parse(record.body) as Record<string, unknown>, _context);
        }
        return;
    }

    // Detect if this is a ProviderCreated event (immediate sync)
    const detail = (_event as Record<string, unknown>).detail as Record<string, unknown> | undefined;
    const detailType = (_event as Record<string, unknown>)['detail-type'] as string | undefined;

    if (detailType === 'LibraryPrepareRequested' && detail) {
        // A reference library prepare: create the provider resource from
        // the collection's samples, register it, write `ready`. Runs here because this
        // Lambda already holds every provider's credentials path.
        const row = await runPrepare({
            tenantId: String(detail.tenantId),
            collectionId: String(detail.collectionId),
            providerId: String(detail.providerId),
        });
        logger.info('Library prepare finished', { status: row.status, collectionId: row.collectionId });
        return;
    }

    if (
        (detailType === 'CollectionItemAdded' || detailType === 'CollectionItemRemoved') &&
        detail
    ) {
        // The item set changed, so every prepared resource built from it is stale.
        // Rows of a collection that is not a library are simply absent.
        const marked = await markStale(
            String(detail.tenant_id ?? detail.tenantId),
            String(detail.collection_id ?? detail.collectionId),
        );
        if (marked) logger.info('Library resources marked stale', { marked, detailType });
        return;
    }

    if (detailType === 'CollectionPurged' && detail) {
        // Only the PURGE deletes provider resources: a soft delete is recoverable, and a
        // recovered library should still work. `CollectionPurged` is emitted once per
        // collection removed from a purged subtree.
        const result = await deleteCollectionResources(
            String(detail.tenant_id ?? detail.tenantId),
            String(detail.collection_id ?? detail.collectionId),
        );
        logger.info('Purged collection resources removed', result);
        return;
    }

    if (detailType === 'ManualSyncRequested' && detail) {
        // Manual sync is an explicit user action: unlike ProviderCreated it does
        // NOT gate on autoSyncModels — the flag controls the NIGHTLY schedule,
        // and "sync this provider now" is precisely what a user with the flag
        // off needs.
        const providerId = detail.providerId as string;
        const tenantId = (detail.tenantId as string) || SYSTEM_TENANT_ID;

        logger.info('Manual sync requested — syncing provider', { providerId, tenantId });

        const provider = await getProvider(tenantId, providerId);
        if (!provider) {
            logger.warn('Provider not found for manual sync', { providerId, tenantId });
            return;
        }

        try {
            await syncProvider(provider);
            logger.info('Manual provider sync completed', { providerId });
        } catch (error) {
            const errMsg = error instanceof Error ? error.message : String(error);
            logger.error('Manual provider sync failed', { providerId, error: errMsg });
        }
        return;
    }

    if (detailType === RUNTIME_DEPLOYMENT_EVENT && detail) {
        // A runtime model became ready, failed or went away: every internal
        // model is a runtime model, so its catalog rows follow the runtime table now
        // rather than at the nightly sync. The descriptor cache is dropped first so the
        // sync reads the transition that triggered it.
        const toStatus = detail.to_status as string | undefined;
        logger.info('Runtime Deployment changed status — syncing the internal provider', {
            installationId: detail.installation_id,
            toStatus,
        });
        runtimeDescriptors()?.invalidate();
        const provider = await getProvider(SYSTEM_TENANT_ID, 'internal');
        if (!provider) {
            logger.warn('No internal provider to sync for a runtime model change');
            return;
        }
        try {
            await syncProvider(provider);
        } catch (error) {
            const errMsg = error instanceof Error ? error.message : String(error);
            logger.error('Internal provider sync after a runtime change failed', { error: errMsg });
        }
        return;
    }

    if (detailType === 'ProviderCreated' && detail) {
        const providerId = detail.providerId as string;
        const tenantId = detail.tenantId as string || SYSTEM_TENANT_ID;

        logger.info('ProviderCreated event received — triggering immediate sync', {
            providerId,
            tenantId,
        });

        const provider = await getProvider(tenantId, providerId);
        if (!provider) {
            logger.warn('Provider not found for immediate sync', { providerId, tenantId });
            return;
        }

        if (!provider.config.autoSyncModels) {
            logger.info('Provider does not have autoSyncModels enabled, skipping', { providerId });
            return;
        }

        try {
            await syncProvider(provider);
            logger.info('Immediate provider sync completed', { providerId });
        } catch (error) {
            const errMsg = error instanceof Error ? error.message : String(error);
            logger.error('Immediate provider sync failed', { providerId, error: errMsg });
        }
        return;
    }

    // Default: nightly scheduled sync of all providers
    logger.info('Catalog sync started');

    // AgentCore infrastructure rates, refreshed once per RUN rather than per provider:
    // they are account-wide AWS rates and have nothing to do with which model
    // providers a tenant registered. This is also what makes them fetched rather than
    // shipped — they used to be a seed file, correct on the day it was written and
    // undetectably wrong on any day after.
    const infraRegion = process.env.AWS_REGION || 'us-east-1';
    const infraDimensions = await applyInfraPricing(SYSTEM_TENANT_ID, infraRegion);

    const providers = await listProviders(SYSTEM_TENANT_ID);
    // Transcribe has nothing to discover (so no autoSyncModels) but does have a rate
    // that moves, so the nightly run still prices it.
    const activeProviders = providers.filter(
        (p) => p.status === 'active' && (p.config.autoSyncModels || PRICE_ONLY_TYPES.has(p.type)),
    );

    logger.info('Active providers for sync', {
        count: activeProviders.length,
        infraRateDimensionsRefreshed: infraDimensions,
    });

    const errors: { providerId: string; error: string }[] = [];

    for (const provider of activeProviders) {
        try {
            await syncProvider(provider);
        } catch (error) {
            const errMsg = error instanceof Error ? error.message : String(error);
            logger.error('Provider sync failed — continuing with next provider', {
                providerId: provider.providerId,
                error: errMsg,
            });
            errors.push({ providerId: provider.providerId, error: errMsg });
        }
    }

    if (errors.length > 0) {
        logger.warn('Catalog sync completed with errors', {
            totalProviders: activeProviders.length,
            failedProviders: errors.length,
            errors,
        });
    } else {
        logger.info('Catalog sync completed successfully', {
            totalProviders: activeProviders.length,
        });
    }
};

export const handler = middy(lambdaHandler).use(
    backgroundMiddleware({ logger, tracer, metrics }),
);
