/**
 * GET /models/pricing/rates — versioned rates, so any domain can price its own
 * cost facts without owning prices or duplicating the formula.
 *
 * WHY THIS EXISTS
 * ---------------
 * Each domain records the cost of what IT consumed, into ITS OWN store. That
 * only works without duplicating pricing if rates come from one place. Reading
 * rates over the API is allowed and is the point; writing another domain's table
 * is not. Models owns rates because it already owns the AWS Price List gateway.
 *
 * Consumed by `shared_utilities.rates.RatesClient`, which caches per region and
 * pins `rate_version` / `effective_from` onto every fact through `rate_ref` — so
 * a later price change never rewrites history, and any recorded amount can be
 * explained after the fact.
 *
 * Query params:
 *   region     (required) the region the consumption happened in. Rates differ
 *              by region, so a region-less answer would be a guess.
 *   dimension  (required) what was consumed — see CostDimension.
 *   provider   (optional, default "bedrock")
 *   resourceId (optional) the model id, for model_tokens.
 *
 * Response: { data: { rates: [...] } }, snake_case field names to match the
 * CostFact contract the consumer builds from.
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { Logger } from '@aws-lambda-powertools/logger';
import { getProviderModel, listInfraRates } from '../../infra/catalog-repository.js';
import { toCatalogModelId } from '../../infra/provider-adapters.js';
import { ANY_REGION } from '../../domain/pricing.js';
import { INFRA_RATE_DIMENSIONS, resolveInfraRate } from '../../domain/infra-rates.js';
import { UNIT_RATE_FIELD, rateFor, unitsInGroup, type RateGroup } from '../../domain/cost-units.js';
import type { UsageUnit } from '../../domain/models.js';

const logger = new Logger({ serviceName: 'models-get-rates' });

/**
 * A rate as a DECIMAL string, never exponential.
 *
 * `String(1e-7)` is `'1e-7'`. This response is a decimal-string contract and
 * `RatesClient` pins whatever it receives onto every cost fact, so an exponential
 * value either fails a consumer's parse or is recorded as a wrong amount. Small
 * per-1k rates are exactly where this bites: they are the values below the
 * threshold at which JavaScript switches notation.
 */
function decimalString(value: number): string {
    if (!Number.isFinite(value)) return '0';
    if (value === 0) return '0';
    if (Math.abs(value) >= 1e-6) return String(value);
    // 12 places matches the storage precision used elsewhere for money; trailing
    // zeros are trimmed so the string stays the shortest exact form.
    const fixed = value.toFixed(12).replace(/0+$/, '');
    return fixed.endsWith('.') ? fixed.slice(0, -1) : fixed;
}

/**
 * Rate groups this route answers for. Mirrors the model-side members of
 * `shared_utilities.cost.CostDimension`, which is the vocabulary every consumer
 * asks in.
 */
const MODEL_RATE_GROUPS: readonly RateGroup[] = [
    'model_tokens',
    'model_images',
    'model_audio',
    'model_video',
    'model_characters',
    'model_compute',
    'model_outputs',
    'model_requests',
];

/**
 * The snake_case component name each unit's rate is served under.
 *
 * The wire contract is snake_case to match the CostFact shape the consumer builds,
 * and the names say what the rate is PER — `input_per_1k`, `per_image`,
 * `per_second` — so a consumer cannot multiply a per-second rate by a count of
 * minutes without the mismatch being visible in the field name.
 */
const RATE_COMPONENT: Readonly<Record<UsageUnit, string>> = {
    inputTokens: 'input_per_1k',
    outputTokens: 'output_per_1k',
    speechInputTokens: 'speech_input_per_1k',
    speechOutputTokens: 'speech_output_per_1k',
    cacheReadTokens: 'cache_read_per_1k',
    cacheWriteTokens: 'cache_write_per_1k',
    images: 'per_image',
    megapixels: 'per_megapixel',
    inferenceSteps: 'per_step',
    audioSeconds: 'per_second',
    videoSeconds: 'per_second',
    characters: 'per_1k',
    computeSeconds: 'per_second',
    outputs: 'per_output',
    requests: 'per_1k',
    // Never served: `model_credits` is deliberately not one of MODEL_RATE_GROUPS (see
    // `RateGroup`). Named only because the table must cover every unit.
    credits: 'per_credit',
};

export const getRates: RouteHandler = async (event, ctx, _params) => {
    const query = event.queryStringParameters ?? {};
    const region = query.region?.trim();
    const dimension = query.dimension?.trim();

    if (!region) {
        return errorResponse(
            400,
            'VALIDATION_ERROR',
            'region is required: rates differ by region, so a region-less rate would be a guess',
        );
    }
    if (!dimension) {
        return errorResponse(400, 'VALIDATION_ERROR', 'dimension is required');
    }

    if (MODEL_RATE_GROUPS.includes(dimension as RateGroup)) {
        const provider = query.provider?.trim() || 'bedrock';
        const resourceId = query.resourceId?.trim();
        if (!resourceId) {
            return errorResponse(
                400,
                'VALIDATION_ERROR',
                `resourceId is required for the ${dimension} dimension`,
            );
        }
        const model = await getProviderModel(ctx.tenantId, provider, resourceId);
        // A caller reports the model id it actually invoked, which for an
        // INFERENCE_PROFILE-only model is the prefixed profile id (us.anthropic...).
        // The catalog keys on the bare foundation-model id, so retry stripped
        // before concluding there is no published rate. Tried in this order so a
        // catalog entry stored under a profile id, if one ever exists, still wins.
        const catalogId = toCatalogModelId(resourceId);
        const resolved =
            model ??
            (catalogId !== resourceId
                ? await getProviderModel(ctx.tenantId, provider, catalogId)
                : null);
        const pricing = resolved?.pricing;
        // The INPUT rate must be a finite number. Non-finite is checked here rather
        // than left to `decimalString`, which renders NaN and Infinity as '0': a
        // `!== undefined` test let a NaN or null rate through, and the caller pins
        // whatever it is served onto a cost fact — so the consumption was recorded
        // as FREE rather than as unpriced. Everything else in this feature is
        // explicit that an unknown rate must never be priced as zero.
        //
        // The OUTPUT rate is allowed to be ABSENT: an embedding model has no output
        // tokens and is legitimately served `output_per_1k: '0'`. Absent is a real
        // answer; NaN is not, so a present-but-non-finite value is still refused.
        //
        // The INPUT rate is now allowed to be absent too, and that is not a
        // degradation: a model priced per image or per second of audio carries no
        // token rate at all, so this dimension has nothing to serve for it and an
        // empty list is the honest answer. Its media rates live on the catalog row
        // and are applied in-domain by the cost calculator; this endpoint speaks
        // only the token dimension, because a rate served under `MODEL_TOKENS`
        // Every rate the model carries for the requested GROUP, keyed by the
        // snake_case component name the CostFact contract uses. A group with no
        // rates at all is answered with an empty list.
        //
        // This served `model_tokens` alone, so a model priced per image or per
        // second of audio had no dimension to be asked about and its rate could not
        // leave this domain — every other domain had to record media consumption as
        // PRICING_UNAVAILABLE even though the catalog held the rate.
        const components: Record<string, string> = {};
        if (pricing) {
            const units = unitsInGroup(dimension as RateGroup);

            // A PRESENT-but-unusable rate (NaN, Infinity, negative) refuses the whole
            // group rather than being omitted like an absent one. `RatesClient`
            // defaults an absent component to zero, so serving the rest of a corrupt
            // card would have the consumer price that unit as FREE — the exact
            // outcome an unknown rate must never produce. Absent is a real answer
            // ("this model does not bill on that unit"); corrupt is not.
            const corrupt = units.filter((unit) => {
                const raw = pricing[UNIT_RATE_FIELD[unit]];
                // `undefined` is an absent key; a stored `null` is a value that was
                // written where a number belongs, which is corrupt rather than
                // considered — and it would otherwise be served as a missing
                // component and defaulted to free by the consumer.
                return raw !== undefined && rateFor(pricing, unit) === null;
            });
            if (corrupt.length > 0) {
                logger.warn('Rate card is unusable for this dimension — reporting no rate', {
                    resourceId,
                    dimension,
                    corruptUnits: corrupt,
                });
                return jsonResponse({ rates: [] });
            }

            for (const unit of units) {
                const rate = rateFor(pricing, unit);
                // Absent is omitted: the component is not one this model bills on.
                if (rate === null) continue;
                components[RATE_COMPONENT[unit]] = decimalString(rate);
            }
        }
        if (!pricing || Object.keys(components).length === 0) {
            // An empty list, not a 404: the caller's contract is "no rate
            // published", which it records as PRICING_UNAVAILABLE. A 404 would
            // read as "wrong request" and invite a retry that cannot succeed.
            return jsonResponse({ rates: [] });
        }

        // The rate we hold belongs to ONE region. Bedrock rates are per-region and
        // a region-scoped override can make two regions differ even where AWS
        // publishes one price, so a rate resolved for another region is not an
        // answer to this question — it is a different number that happens to be
        // adjacent. This endpoint requires `region` precisely because a region-less
        // rate would be a guess; serving the stored rate whatever region was asked
        // made that requirement decorative.
        //
        // `ANY_REGION` is served for every region: a wildcard override is
        // region-agnostic by construction.
        const rateRegion = pricing.region;
        if (rateRegion !== ANY_REGION && rateRegion !== region) {
            // Logged, not silent: an unpriced dimension is a real accounting gap,
            // and "the catalog is configured for another region" is the one
            // explanation the caller cannot infer from an empty list.
            logger.warn('Rate held for a different region — reporting no rate', {
                resourceId,
                requestedRegion: region,
                rateRegion,
                hint: 'register a provider configured for this region to price it',
            });
            return jsonResponse({ rates: [] });
        }

        // Rate tables for other billing modes, so a consumer pricing BATCH work is
        // not silently served the on-demand rate.
        const variants = Object.fromEntries(
            Object.entries(pricing.variants ?? {}).map(([name, card]) => [
                name,
                Object.fromEntries(
                    unitsInGroup(dimension as RateGroup)
                        .map((unit) => [RATE_COMPONENT[unit], rateFor(card, unit)] as const)
                        .filter(([, rate]) => rate !== null)
                        .map(([component, rate]) => [component, decimalString(rate as number)]),
                ),
            ]).filter(([, card]) => Object.keys(card as object).length > 0),
        );

        return jsonResponse({
            rates: [
                {
                    dimension,
                    // The region the rate actually applies to. For a wildcard rate
                    // that is the region asked about, since it applies everywhere.
                    region: rateRegion && rateRegion !== ANY_REGION ? rateRegion : region,
                    provider,
                    // Echo the id the caller asked about, not the catalog id it
                    // resolved through: the consumer stamps resource_id onto the
                    // fact from its own request, so returning a different id here
                    // would make the rate look like it belonged to another model.
                    resource_id: resourceId,
                    ...components,
                    ...(Object.keys(variants).length > 0 ? { variants } : {}),
                    currency: pricing.currency ?? 'USD',
                    // The catalog advances effectiveFrom only when the rate
                    // actually changes, so it doubles as the rate version.
                    rate_version: pricing.effectiveFrom ?? 'unversioned',
                    effective_from: pricing.effectiveFrom ?? '1970-01-01T00:00:00Z',
                    source: pricing.source,
                },
            ],
        });
    }

    if (INFRA_RATE_DIMENSIONS.includes(dimension)) {
        // Read from what catalog sync fetched and persisted, not from a file. Before
        // the first successful fetch there are no rows and this answers "no rate
        // published" — which a consumer records as PRICING_UNAVAILABLE. That is the
        // honest state, and strictly better than the seed file it replaces, which
        // answered with a number nothing could confirm was still current.
        const rate = resolveInfraRate(await listInfraRates(ctx.tenantId), dimension, region);
        if (!rate) {
            logger.info('No infrastructure rate published for this dimension', {
                dimension,
                region,
                hint: 'catalog sync fetches these from the AWS Price List; check its last run',
            });
            return jsonResponse({ rates: [] });
        }
        return jsonResponse({
            rates: [
                {
                    dimension,
                    region,
                    provider: 'aws',
                    resource_id: query.resourceId?.trim() ?? '',
                    ...rate.values,
                    currency: rate.currency ?? 'USD',
                    rate_version: rate.rateVersion,
                    effective_from: rate.effectiveFrom,
                    source: 'aws-published',
                },
            ],
        });
    }

    return errorResponse(
        400,
        'VALIDATION_ERROR',
        `unknown dimension '${dimension}'`,
        undefined,
        [
            {
                field: 'dimension',
                message: `expected one of: ${[...MODEL_RATE_GROUPS, ...INFRA_RATE_DIMENSIONS].join(', ')}`,
            },
        ],
    );
};
