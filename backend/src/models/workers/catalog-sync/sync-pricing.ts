/**
 * Catalog-sync pricing step — fetches every model's rate from the API of the
 * provider that charges it, and persists it CHANGE-ONLY.
 *
 * EVERY RATE IS FETCHED, WITH ONE DOCUMENTED EXCEPTION.
 * -----------------------------------------------------
 * There is no curated table. Each provider type is priced from its own API on every
 * catalog refresh:
 *
 *   bedrock    → AWS Price List (`infra/pricing-gateway.ts`), unit-driven across
 *                both the legacy and Marketplace catalogs, region-filtered
 *   fal        → the fal models API (`infra/fal-pricing.ts`)
 *   fireworks  → the Fireworks models API (`infra/fireworks-pricing.ts`)
 *   twelvelabs → no rate API is exposed; models are left UNPRICED and counted
 *
 * A shipped price is wrong the moment the vendor moves it, with nothing in the
 * system able to detect that — so a model the provider does not price is left
 * unpriced, and the cost calculator reports an explicit unknown rather than a
 * plausible number. Unpriced is a state every consumer already handles; a stale
 * rate is not.
 *
 * THE EXCEPTION: `domain/price-seed.ts`
 * ------------------------------------
 * A provider can PUBLISH a price and not expose it through its own rate API. The
 * AWS Price List carries no product for the thirteen Stability AI Image Services,
 * while AWS documents a per-generation price for every one of them. Reporting those
 * unpriced was not caution but a hole — the biggest real charges in the account were
 * the ones reporting nothing.
 *
 * So seeds exist, and they are the LAST RESORT, structurally rather than by
 * convention:
 *
 *   1. an operator override (`PRICE_OVERRIDE#`) — shadows everything, because it
 *      exists precisely to correct a provider API that is wrong;
 *   2. the provider's own API — the source for all but a handful of models;
 *   3. a seed (`PRICE_SEED#`) — consulted only when the API yielded nothing.
 *
 * Being weakest is what stops the file becoming a price table: the day AWS publishes
 * one of these rates, the API value takes over and the seed goes inert with nobody
 * editing it. Seeds also require `source` and `note` at the type level, so a seeded
 * number always says where it came from and when it was read.
 *
 * ADDING A SEED IS A LAST RESORT, NOT A SHORTCUT. If the provider's API exposes the
 * rate under a name that did not match, the fix is a slug alias in
 * `PRICING_SLUG_ALIASES` — not a number in the repository. See the file's own
 * docstring before adding an entry.
 *
 * Rates are written change-only: a model's `pricing` and a durable PRICE_HISTORY
 * entry are persisted only when the resolved rate differs from what is stored, so a
 * nightly sync touches pricing only when a provider's prices actually move.
 */

import { loadRuntimeImageEntries } from './sync-internal-image.js';
import { loadRuntimeVideoEntries } from './sync-internal-video.js';
import { loadRuntimeTextEmbedEntries } from './sync-internal-text-embed.js';
import { loadRuntimeVisionEntries } from './sync-internal-vision.js';
import { loadRuntimeTextGenerateEntries } from './sync-internal-text-generate.js';
import { loadRuntimeSegmentEntries } from './sync-internal-segment.js';
import { loadRuntimeUpscaleEntries } from './sync-internal-upscale.js';
import { Logger } from '@aws-lambda-powertools/logger';
import { SEEDED_PRICES } from '../../domain/price-seed.js';
import {
    resolvePricing,
    pricingChanged,
    provenanceChanged,
    type PriceOverride,
    type ProviderRate,
} from '../../domain/pricing.js';
import { fetchBedrockPriceList } from '../../infra/pricing-gateway.js';
import { fetchAgentCoreRates } from '../../infra/agentcore-pricing.js';
import { fetchFalRates } from '../../infra/fal-pricing.js';
import { fetchInternalModelRates, fetchTranscribeRates } from '../../infra/compute-pricing.js';
import { loadRuntimeAudioEntries } from './sync-internal-audio.js';
import { extractFireworksRates } from '../../infra/fireworks-pricing.js';
import {
    listPriceOverrides,
    listPriceSeeds,
    hydratePriceSeeds,
    updateProviderModelPricing,
    putPriceHistory,
    putInfraRate,
} from '../../infra/catalog-repository.js';
import type { Provider, ProviderModel } from '../../domain/models.js';

const logger = new Logger({ serviceName: 'catalog-sync-pricing' });

/**
 * Fetch the rate map for one provider from that provider's API.
 *
 * A fetch failure returns an EMPTY map rather than throwing: catalog sync's job is
 * to keep the model catalog current, and losing pricing for one run must not lose
 * the discovery too. An empty map leaves existing rates untouched (a null
 * resolution never overwrites a stored rate), so the effect of an outage is a
 * pricing refresh that did not happen — not a catalog that lost its prices.
 */
async function fetchRatesFor(
    provider: Provider,
    region: string,
    apiKey: string | undefined,
    modelIds: readonly string[],
    rawEntries: readonly unknown[] | undefined,
): Promise<Record<string, ProviderRate>> {
    try {
        switch (provider.type) {
            case 'bedrock':
                // IAM-authenticated: the Lambda's own identity signs the Price List
                // call, so no key is needed or expected here.
                return await fetchBedrockPriceList(region);
            case 'fal':
                if (!apiKey) break;
                // fal's pricing route requires the ids to price — there is no
                // list-everything form — so it is asked for exactly the endpoints this
                // sync discovered.
                return await fetchFalRates(apiKey, modelIds);
            case 'fireworks':
                // No fetch: every Fireworks pricing surface was probed and none
                // publishes a rate, so the entries discovery already returned are
                // interpreted instead. Yields nothing today — Fireworks models are
                // unpriced until an operator override supplies a rate — and starts
                // yielding rates with no deploy if Fireworks adds a price field.
                return extractFireworksRates(rawEntries ?? []);
            case 'internal':
                // In-account models: priced from the AWS Price List on the facts of
                // where they run — a SageMaker model's routable home Deployment
                // (instance type and region) or a Lambda model's memory and
                // architecture, both from its target descriptor.
                return await fetchInternalModelRates(region, [
                    ...(await loadRuntimeAudioEntries()),
                    ...(await loadRuntimeImageEntries()),
                    ...(await loadRuntimeVideoEntries()),
                    ...(await loadRuntimeTextEmbedEntries()),
                    ...(await loadRuntimeVisionEntries()),
                    ...(await loadRuntimeTextGenerateEntries()),
                    ...(await loadRuntimeSegmentEntries()),
                    ...(await loadRuntimeUpscaleEntries()),
                ]);
            case 'aws-transcribe':
                return await fetchTranscribeRates(region);
            default:
                // No rate API exposed (twelvelabs, elevenlabs, audioshake, custom
                // endpoints). ElevenLabs bills in plan-dependent CREDITS rather than a
                // flat published USD-per-character rate, so there is no stable figure to
                // seed the way Meta's per-token page price is seeded — a credit rate
                // varies by subscription tier and would be wrong for most tenants.
                // AudioShake is the same shape: discovery records each model's
                // `creditsPerMinute` for display, but USD per credit is negotiated per
                // account, so `perCredit` comes only from an operator override.
                // Left unpriced and counted below, which is the honest answer; an
                // operator supplies the tenant's own effective rate through the
                // override API.
                return {};
        }
        logger.warn('No credential available for provider rate discovery', {
            providerId: provider.providerId,
            type: provider.type,
        });
        return {};
    } catch (error) {
        logger.error('Provider rate discovery failed; leaving stored rates untouched', {
            providerId: provider.providerId,
            type: provider.type,
            error: error instanceof Error ? error.message : String(error),
        });
        return {};
    }
}

/**
 * Resolve and persist pricing for one provider's models.
 *
 * @param existingModels Catalog state BEFORE this sync's upsert (source of the
 *        current rate to diff against; upsert preserves pricing).
 * @param discoveredModels Models discovered this sync (the set to price).
 * @param apiKey The provider's credential, for the providers whose rate API needs
 *        one. Bedrock signs with the Lambda's IAM identity instead.
 * @returns Count of models whose rate changed (and were written).
 */
export async function applyProviderPricing(
    provider: Provider,
    region: string,
    existingModels: ProviderModel[],
    discoveredModels: ProviderModel[],
    apiKey?: string,
    rawEntries?: readonly unknown[],
): Promise<{ changed: number; unpriced: number }> {
    const tenantId = provider.tenantId;
    const providerId = provider.providerId;

    const [providerRates, overrides] = await Promise.all([
        fetchRatesFor(
            provider,
            region,
            apiKey,
            discoveredModels.map((m) => m.providerModelId),
            rawEntries,
        ),
        listPriceOverrides(tenantId),
    ]);

    // Hydrate the committed seeds CHANGE-ONLY. Read first, then write only the rows
    // that actually differ, then merge in memory — so a steady state costs zero writes
    // and the result does not depend on a read seeing something written milliseconds
    // earlier.
    //
    // Restricted to models this sync actually DISCOVERED, so a provider's sync can
    // never write rows for another provider's models, and a seed for a model that no
    // longer exists stops being rewritten.
    const discoveredIds = new Set(discoveredModels.map((m) => m.providerModelId));
    const applicableSeeds = SEEDED_PRICES.filter((s) => discoveredIds.has(s.providerModelId));
    const storedSeeds = await listPriceSeeds(tenantId);
    const seedWrites = await hydratePriceSeeds(tenantId, applicableSeeds, storedSeeds);
    // The committed file is authoritative for the models it covers; rows for models
    // this sync did not discover are kept so another region's or provider's seeds are
    // not dropped from the resolution set.
    const seedKey = (s: { region: string; providerModelId: string; effectiveFrom: string }) =>
        `${s.region}\u0000${s.providerModelId}\u0000${s.effectiveFrom}`;
    const applicableKeys = new Set(applicableSeeds.map(seedKey));
    const seeds = [
        ...(applicableSeeds as unknown as PriceOverride[]),
        ...storedSeeds.filter((row) => !applicableKeys.has(seedKey(row))),
    ];
    const currentByModel = new Map(existingModels.map((m) => [m.providerModelId, m.pricing]));

    let changed = 0;
    let provenanceRefreshed = 0;
    let unpriced = 0;
    const now = new Date().toISOString();

    for (const model of discoveredModels) {
        // Region matters: the same model can carry different rates in different
        // regions, and pricing an eu-west-1 invocation at us-east-1 rates is a
        // silent accounting error rather than a visible failure.
        const next = resolvePricing(model.providerModelId, providerRates, {
            region: model.region || region,
            overrides,
            seeds,
            at: now,
            // Lets an unattributed per-second rate be assigned to audio or video from
            // what the model actually produces, instead of being guessed or dropped.
            modalities: [...(model.outputModalities ?? []), ...(model.inputModalities ?? [])],
        });
        const current = currentByModel.get(model.providerModelId);

        if (!next) {
            unpriced += 1;
            continue; // no rate resolved — never overwrite an existing one
        }

        const rateChanged = pricingChanged(current, next);
        // A rate can be unchanged while the row's PROVENANCE is now wrong — the
        // catalog row carries no region in its key, so two regions resolving the
        // same number left the stored `region`/`source` describing the previous
        // sync. Refreshed without advancing `effectiveFrom` or appending history,
        // both of which mean "the price moved".
        const metadataOnly = !rateChanged && provenanceChanged(current, next);
        if (!rateChanged && !metadataOnly) {
            continue; // unchanged → no write
        }

        const pricing = {
            ...next,
            effectiveFrom: rateChanged ? now : (current?.effectiveFrom ?? now),
        };
        // Keyed on the model's providerId: the namespace discovery stored the row under
        // (see `catalogProviderIdFor` in catalog-sync/index.ts).
        await updateProviderModelPricing(tenantId, model.providerId, model.providerModelId, pricing);
        if (!rateChanged) {
            provenanceRefreshed += 1;
            continue;
        }
        await putPriceHistory({
            tenantId,
            providerId: model.providerId,
            providerModelId: model.providerModelId,
            effectiveFrom: now,
            pricing,
        });
        changed += 1;
    }

    logger.info('Pricing applied', {
        providerId,
        providerType: provider.type,
        region,
        models: discoveredModels.length,
        ratesFetched: Object.keys(providerRates).length,
        overrides: overrides.length,
        // Seeds in play, and how many rows this sync actually had to write. A steady
        // state should show zero written; a non-zero count means the committed file
        // moved, which is worth seeing in the log rather than inferring.
        seeds: seeds.length,
        seedRowsWritten: seedWrites.written,
        seedRowsUnchanged: seedWrites.unchanged,
        changed,
        // Rows whose rate held but whose region/source was restated. Separate from
        // `changed` so a reader cannot mistake a provenance refresh for a price
        // move — the whole point of keeping the two apart.
        provenanceRefreshed,
        // The coverage number. A provider whose API stopped stating prices shows up
        // here as a jump in unpriced models, rather than only as a shortfall in a
        // cost report weeks later.
        unpriced,
    });

    return { changed, unpriced };
}

/**
 * Refresh the AgentCore infrastructure rates for a region.
 *
 * Once per sync RUN, not per provider: these are account-wide AWS rates, unrelated to
 * which model providers a tenant has registered. Failure is logged and swallowed —
 * the previously persisted rates stay in place, so an outage costs a refresh rather
 * than the rates themselves.
 *
 * @returns How many dimensions were persisted.
 */
export async function applyInfraPricing(tenantId: string, region: string): Promise<number> {
    try {
        const rows = await fetchAgentCoreRates(region);
        for (const row of rows) {
            await putInfraRate(tenantId, row);
        }
        logger.info('Infrastructure rates refreshed', {
            region,
            dimensions: rows.length,
        });
        return rows.length;
    } catch (error) {
        logger.error('Infrastructure rate refresh failed; keeping the persisted rates', {
            region,
            error: error instanceof Error ? error.message : String(error),
        });
        return 0;
    }
}
