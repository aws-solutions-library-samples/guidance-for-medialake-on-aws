/**
 * Per-invocation cost calculation — pure functions, NO AWS SDK imports.
 *
 * Cost is the sum over every MEASURED, NON-ZERO billable quantity:
 *   Σ (quantity ÷ unit scale) × rate for that unit
 * which for a chat turn is the familiar
 *   (inputTokens / 1000 × inputPer1kTokens) + (outputTokens / 1000 × outputPer1kTokens)
 * plus its cache-read and cache-write tokens when the prompt used a cache point,
 * and for a transcription is `audioSeconds × perAudioSecond`.
 *
 * FOUR WAYS AN AMOUNT CAN BE UNKNOWN, AND NONE OF THEM IS ZERO
 * ------------------------------------------------------------
 * This function used to read exactly two token fields, so every non-text
 * invocation — which reports no token counts, because a transcription has none —
 * multiplied out to exactly $0 with no reason attached. Stored, that is
 * indistinguishable from a call that cost nothing, and it is the drift the cost
 * reconciler then reports against the AWS bill with no way to explain it.
 *
 *   PRICING_UNAVAILABLE — the model has no rate card at all.
 *   UNPRICED_UNIT       — it has one, but not for what this invocation consumed.
 *   USAGE_UNAVAILABLE   — the model bills for something nobody measured.
 *   USAGE_INVALID       — a quantity came back as NaN, Infinity, or negative.
 *
 * Each names a different fix. Unknown is a state every consumer handles; a
 * confident zero is not, which is why an invocation with no measured quantity at
 * all is UNKNOWN rather than free.
 *
 * WHY THE CALLER DECLARES `expected`
 * ----------------------------------
 * A rate card cannot tell you what an invocation consumed. Titan Multimodal
 * Embeddings carries a token rate AND a per-image rate; a text-only embed against
 * it legitimately measures tokens and no images, so requiring a quantity for every
 * priced unit would report unknown for a cost that is perfectly knowable. The
 * caller knows which units its invocation actually billed on, so it says so, and
 * this function then insists on a quantity AND a rate for each of them. That is
 * what catches the case a provider silently stops reporting a count.
 */

import type {
    CostResult,
    CostUnknownReason,
    ModelPricing,
    UsageQuantities,
    UsageUnit,
} from './models.js';
import {
    DEFAULT_VARIANT,
    billableUnits,
    costForUnit,
    invalidQuantities,
    isKnownTier,
    isKnownVariant,
    rateFor,
    resolveRateCard,
} from './cost-units.js';

/**
 * The only thing pricing needs from a model.
 *
 * Narrower than `ResolvedModel` (which it still accepts) because the async job
 * worker holds a job payload, not a resolved model, and had to fabricate a
 * 20-field object to call this — one whose `metadata: {}` meant every batch and
 * image job priced as PRICING_UNAVAILABLE regardless of the catalog's real rate.
 */
export interface PriceableModel {
    metadata?: { pricing?: ModelPricing };
}

/** How an invocation was priced beyond the raw quantities. */
export interface CostOptions {
    /**
     * Units the caller knows this invocation billed on. Each must have a measured
     * quantity and a rate, or the amount is reported unknown rather than partial.
     */
    expected?: readonly UsageUnit[];
    /**
     * Units whose recorded quantity is a FLOOR rather than the billable total —
     * some of the work was measured and some was not.
     *
     * Distinct from an absent quantity because the partial number is still worth
     * recording: a video embed where one of two assets came back without clip
     * ranges genuinely processed the seconds it reports, and reporting them keeps
     * the usage view honest. What must not happen is pricing that floor as though
     * it were the total, which is an understated charge that looks complete.
     */
    incomplete?: readonly UsageUnit[];
    /**
     * Which BILLING MODE applies — `batch` for batch inference. Strict: a mode the
     * model has no rate table for makes the cost unknown, because pricing batch
     * work at on-demand rates reports double the truth. Defaults to `on-demand`.
     */
    variant?: string;
    /**
     * Which OUTPUT TIER was produced (`standard-1024x1024`). Best-effort: most
     * endpoints charge one rate for every tier, so an unrecognized tier uses the
     * base rate rather than making the cost unknown.
     */
    tier?: string;
}

/**
 * Sum USD amounts without float drift: 0.1 + 0.2 must be 0.3, not
 * 0.30000000000000004, and a long run of small attempts must not creep.
 *
 * Neumaier compensated summation keeps the low-order bits each addition drops, and
 * the total is then rounded to 1e-12 USD (a trillionth of a dollar), far below any
 * rate this module prices, so the rounding only removes representation noise.
 * The output stays a plain number, as before.
 */
export function sumMoney(amounts: number[]): number {
    let sum = 0;
    let compensation = 0;
    for (const x of amounts) {
        const t = sum + x;
        compensation += Math.abs(sum) >= Math.abs(x) ? sum - t + x : x - t + sum;
        sum = t;
    }
    if (!Number.isFinite(sum)) return sum;
    return Math.round((sum + compensation) * 1e12) / 1e12;
}

/**
 * Calculate the cost of a single invocation attempt.
 *
 * @param model - The resolved model with pricing metadata
 * @param usage - Measured billable quantities from the invocation
 * @param options - Expected units and the rate variant in force
 */
export function calculateCost(
    model: PriceableModel,
    usage: UsageQuantities,
    options: CostOptions = {},
): CostResult {
    const pricing = model.metadata?.pricing;

    if (!pricing) {
        return { totalCost: null, currency: 'USD', reason: 'PRICING_UNAVAILABLE' };
    }

    const currency = pricing.currency || 'USD';
    const variant = options.variant ?? DEFAULT_VARIANT;
    const expected = options.expected ?? [];
    const provenance = {
        variant,
        // Recorded only when the model actually prices this tier separately, so the
        // record does not imply a tiered rate was applied when the base one was.
        ...(isKnownTier(pricing, options.tier) ? { tier: options.tier } : {}),
        pricingSource: pricing.source,
        pricingEffectiveDate: pricing.priceListEffectiveDate ?? pricing.effectiveFrom,
    };

    // A named billing mode the model has no table for would otherwise be priced at
    // the base rate — a batch job at on-demand rates is double the truth. Refused
    // rather than approximated: the amount is genuinely not known for these
    // conditions. An unknown TIER is fine and falls through to the base rate.
    if (!isKnownVariant(pricing, variant)) {
        return {
            totalCost: null,
            currency,
            reason: 'PRICING_UNAVAILABLE',
            ...provenance,
        };
    }

    const card = resolveRateCard(pricing, { variant, tier: options.tier });

    // A quantity that is not a usable number means the provider response was
    // misread. Refused before pricing, because pricing it as absent would hide
    // the misread behind a total that looks ordinary.
    const invalid = invalidQuantities(usage);
    if (invalid.length > 0) {
        return unknown('USAGE_INVALID', invalid);
    }

    // Declared billable but never measured. Checked before rate lookup: when the
    // quantity is unknown, whether a rate exists for it changes nothing.
    const unmeasured = expected.filter((unit) => usage[unit] === undefined);
    const incomplete = options.incomplete ?? [];
    if (unmeasured.length > 0 || incomplete.length > 0) {
        return unknown('USAGE_UNAVAILABLE', [...new Set([...unmeasured, ...incomplete])]);
    }

    // Nothing measured and nothing declared: the provider reported no consumption
    // at all. Recording $0 here is the silent-free outcome this module exists to
    // prevent — a per-request endpoint, or a response whose usage block was
    // missed, both land here and neither was free.
    const billable = billableUnits(usage);
    if (billable.length === 0 && expected.length === 0) {
        return unknown('USAGE_UNAVAILABLE', []);
    }

    const appliedRates: Partial<Record<UsageUnit, number>> = {};
    const unpriced: UsageUnit[] = [];
    const informational: UsageUnit[] = [];
    const terms: number[] = [];

    // Expected units are priced even at a measured zero, so a missing rate on a
    // unit the invocation genuinely billed on is caught rather than skipped.
    for (const unit of new Set<UsageUnit>([...billable, ...expected])) {
        const rate = rateFor(card, unit);
        if (rate === null) {
            // Only a DECLARED unit can void the amount. A side quantity the card does
            // not price is recorded and reported, not charged: the image paths measure
            // megapixels whenever a request states a size, and a model priced per
            // image is fully priceable on the unit it bills on. Voiding on the extra
            // measurement would make a priceable invocation report unknown purely
            // because more was measured — the opposite of the intent.
            //
            // The safety this trades away is covered by `expected`: a caller declares
            // what it believes the invocation billed on, and an unpriced DECLARED unit
            // still voids the total.
            if (expected.includes(unit)) unpriced.push(unit);
            else informational.push(unit);
            continue;
        }
        appliedRates[unit] = rate;
        terms.push(costForUnit(unit, usage[unit] ?? 0, rate));
    }

    if (unpriced.length > 0) {
        return unknown('UNPRICED_UNIT', unpriced);
    }

    // Nothing at all could be priced, yet something was measured: the model has a
    // rate card but none of it applies to what this invocation consumed. Charging the
    // empty sum would report $0 for real work — the outcome this module exists to
    // prevent — so it is unknown even though no unit was DECLARED. This is what keeps
    // a transcription against a token-priced model from reading as free.
    if (Object.keys(appliedRates).length === 0 && informational.length > 0) {
        return unknown('UNPRICED_UNIT', informational);
    }

    return {
        totalCost: sumMoney(terms),
        currency,
        appliedRates,
        // Measured, recorded, and not charged because this model does not bill on
        // them, while something else it does bill on WAS priced. Surfaced so "the
        // total ignores these quantities" is visible rather than inferred.
        ...(informational.length > 0 ? { unratedUnits: informational } : {}),
        ...provenance,
    };

    function unknown(reason: CostUnknownReason, units: UsageUnit[]): CostResult {
        return {
            totalCost: null,
            currency,
            reason,
            ...(units.length > 0 ? { unpricedUnits: units } : {}),
            ...provenance,
        };
    }
}

/**
 * Accumulate costs across multiple retry attempts.
 *
 * If any attempt has a null totalCost, the accumulated result is null too and
 * carries that attempt's reason and units — a partial sum would understate the
 * charge while looking complete. Retries bill, so the known amounts are summed
 * rather than averaged or maxed.
 */
export function accumulateCosts(costs: CostResult[]): CostResult {
    if (costs.length === 0) {
        return { totalCost: null, currency: 'USD', reason: 'USAGE_UNAVAILABLE' };
    }

    // The first unavailable attempt supplies the reason: reporting
    // PRICING_UNAVAILABLE for a model that IS priced but was asked to explain
    // audio seconds would send whoever reads it to fix the wrong thing.
    const unavailable = costs.find((c) => c.totalCost === null);
    if (unavailable) {
        const units = [
            ...new Set(costs.flatMap((c) => (c.totalCost === null ? (c.unpricedUnits ?? []) : []))),
        ];
        return {
            totalCost: null,
            currency: unavailable.currency || 'USD',
            reason: unavailable.reason ?? 'USAGE_UNAVAILABLE',
            ...(units.length > 0 ? { unpricedUnits: units } : {}),
            ...(unavailable.variant ? { variant: unavailable.variant } : {}),
        };
    }

    const totalCost = sumMoney(costs.map((c) => c.totalCost as number));

    // All attempts ran against the same model under the same conditions, so the
    // rate snapshot is shared.
    const first = costs[0];
    return {
        totalCost,
        currency: first.currency || 'USD',
        ...(first.appliedRates ? { appliedRates: first.appliedRates } : {}),
        ...(first.variant ? { variant: first.variant } : {}),
        pricingSource: first.pricingSource,
        pricingEffectiveDate: first.pricingEffectiveDate,
    };
}
