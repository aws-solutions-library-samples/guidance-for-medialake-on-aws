/**
 * Reading rates out of a provider's own payload — pure functions, NO SDK imports.
 *
 * WHY THIS IS A SEARCH AND NOT A FIELD PATH
 * -----------------------------------------
 * Every rate this service holds must come from a provider API, because a rate
 * compiled in is a rate that needs a deploy to correct, cannot differ per region,
 * and is wrong the moment the vendor moves it. AWS publishes rates in a documented
 * shape (`terms.OnDemand[].priceDimensions[].{unit,pricePerUnit}`), so
 * `infra/pricing-gateway.ts` reads it directly.
 *
 * fal and Fireworks publish per-model metadata whose pricing shape is neither
 * versioned nor guaranteed, and a hardcoded field path against an unversioned
 * payload fails in the worst available way: it silently finds nothing, every model
 * resolves unpriced, and the cost report keeps working while reporting less spend
 * than the bill. So instead of asserting a path, this walks the payload for
 * (amount, unit) evidence in the two forms a JSON API can express it:
 *
 *   1. SIBLING form  — `{ "price": "0.025", "unit": "per megapixel" }`
 *   2. KEY-ENCODED   — `{ "price_per_megapixel": "0.025" }`
 *
 * and reports, per model, whether it found anything. A provider that changes its
 * wording then shows up as a logged unpriced count with a sample of the keys it
 * actually sent — a pointer to the one edit needed — rather than as spend that
 * quietly went missing.
 *
 * WHAT IT REFUSES
 * ---------------
 * A number with no interpretable unit is NOT taken as a rate. "0.025" with no unit
 * could be per image, per megapixel, or per second, and guessing which is how a
 * confidently wrong total gets produced. Unfiled amounts are counted instead.
 */

import type { RateCard } from './models.js';
import { parseRateUnit, parseTokenSide, rateFieldFor, toFieldScale } from './cost-units.js';

/** What an extraction found, and what it could not interpret. */
export interface ExtractedRates {
    /** Rates in the scale each rate field is defined in. */
    rates: RateCard;
    /**
     * A duration rate whose wording did not say audio or video. Held apart rather
     * than guessed — the caller attributes it from the model's modalities, and a
     * transcription priced at a video rate would be a confident wrong number.
     */
    perSecondUnattributed?: number;
    /**
     * Amounts that looked like prices but carried no interpretable unit, and units
     * with no amount. Surfaced so an unreadable payload is a visible number rather
     * than an absence.
     */
    uninterpreted: string[];
}

/** Keys whose value is an amount of money. */
const AMOUNT_KEY = /(?:^|_|\.|\b)(price|cost|amount|rate|usd)(?:$|_|\.|\b)/i;

/** Keys whose value states the unit that amount is per. */
const UNIT_KEY = /(?:^|_|\b)(unit|units|per|billing|billing_type|price_type|metric)(?:$|_|\b)/i;

/** Keys that are containers worth descending into rather than rates themselves. */
const MAX_DEPTH = 6;

/**
 * Extract every rate an object graph states, wherever it states it.
 *
 * TWO RULES LEARNED FROM A LIVE FALSE POSITIVE
 * --------------------------------------------
 * Run against the live Fireworks catalog, an earlier version of this function
 * produced `perInferenceStep: 198000000000` for
 * `accounts/fireworks/models/step-3p7-flash-nvfp4`. It had taken
 * `baseModelDetails.parameterCount` ("198000000000") as an amount, and read the unit
 * "step" out of the MODEL NAME. One invented rate is worse than a hundred missing
 * ones, so both causes are now closed:
 *
 *   1. A unit is read ONLY from the field's own key or an explicit unit sibling in
 *      the same object — never from the enclosing path, which carries model ids that
 *      happen to contain words like "step", "second" or "image".
 *   2. A value is money only if its KEY says so (price/cost/amount/rate/usd) or the
 *      object states a unit alongside it. A bare number under an operational key is
 *      not a price, however numeric it looks.
 *
 * @param payload The provider's model entry (or its pricing sub-object).
 * @param resourceId The model id, used only for log context — deliberately NOT fed
 *   into unit or side detection.
 */
export function extractRates(payload: unknown, resourceId: string = ''): ExtractedRates {
    const rates: Record<string, number> = {};
    const uninterpreted: string[] = [];
    let perSecondUnattributed: number | undefined;

    const file = (field: string, value: number, isUnattributedSecond: boolean): void => {
        if (isUnattributedSecond) {
            // Keep the lowest quote when a payload states several: a duration rate is
            // per-second here, and taking the larger of two spellings of the same
            // price would overstate every invocation.
            perSecondUnattributed =
                perSecondUnattributed === undefined
                    ? value
                    : Math.min(perSecondUnattributed, value);
            return;
        }
        // First writer wins. A payload that states the same rate twice is stating one
        // price, and later duplicates are the same number; a payload that states two
        // different prices for one unit is ambiguous, and the first is no worse a
        // choice than the last while being deterministic.
        if (rates[field] === undefined) rates[field] = value;
    };

    /**
     * @param keyPath Enclosing KEYS only (never the resource id), so a side written
     *   as `pricing.output.price` is still readable while a model named
     *   "…-output-preview" cannot masquerade as one.
     */
    const visit = (node: unknown, keyPath: string, depth: number): void => {
        if (depth > MAX_DEPTH || node === null || typeof node !== 'object') return;

        if (Array.isArray(node)) {
            for (const entry of node) visit(entry, keyPath, depth + 1);
            return;
        }

        const record = node as Record<string, unknown>;

        // An explicit unit stated beside the amount, e.g. { price, unit }.
        const unitText = Object.entries(record)
            .filter(([key, value]) => typeof value === 'string' && UNIT_KEY.test(key))
            .map(([, value]) => value as string)
            .join(' ');

        for (const [key, value] of Object.entries(record)) {
            const amount = asAmount(value);
            if (amount === null) {
                visit(value, `${keyPath}.${key}`, depth + 1);
                continue;
            }

            // Rule 2: a number is only money when its KEY says so, or the object states
            // a unit AND this is the object's single value-bearing field.
            //
            // The bare "has a unit sibling" test was too loose: an object like
            // `{ unit: "images", contextLength: 262144 }` would make the context length
            // a per-image rate. A unit sibling is evidence about the value it
            // accompanies, which is unambiguous exactly when there is one such value.
            const looksLikeMoney =
                AMOUNT_KEY.test(key) || (unitText !== '' && numericFieldCount(record) === 1);
            if (!looksLikeMoney) continue;

            // Rule 1: the unit comes from the key and any explicit unit sibling. The
            // enclosing key path is allowed (it is provider-authored structure), the
            // resource id is not (it is a model name).
            const parsed =
                parseRateUnit(`${key} ${unitText}`) ?? parseRateUnit(`${keyPath}.${key}`);
            if (!parsed) {
                uninterpreted.push(`${keyPath}.${key}`);
                continue;
            }

            const side = parseTokenSide(`${keyPath}.${key} ${unitText}`);
            const target = rateFieldFor(parsed, side);
            if (!target) {
                // A token price whose side is unstated: unusable, because charging an
                // output rate as input is a wrong number rather than a partial one.
                uninterpreted.push(`${keyPath}.${key}`);
                continue;
            }

            file(
                target.field,
                toFieldScale(amount, parsed, target.scale),
                target.field === 'perSecondUnattributed',
            );
        }
    };

    // `root` rather than the resource id: see rule 1.
    visit(payload, 'root', 0);

    return {
        rates: rates as RateCard,
        ...(perSecondUnattributed !== undefined ? { perSecondUnattributed } : {}),
        uninterpreted,
    };
}

/**
 * A monetary amount as a number, or null when the value is not one.
 *
 * Strings are accepted because a provider that cares about precision publishes
 * decimals as text — the same reason this platform stores rates as strings. An
 * empty string is refused rather than read as 0: `Number('')` is 0, and a rate of
 * zero asserts the model is free.
 */
function asAmount(value: unknown): number | null {
    if (typeof value === 'number') {
        return Number.isFinite(value) && value >= 0 ? value : null;
    }
    if (typeof value !== 'string') return null;
    const text = value.trim().replace(/^\$/, '');
    if (text === '') return null;
    // Refuse anything that is not purely numeric: "0.025 per image" is a unit
    // statement, not an amount, and slicing a number out of it invents precision.
    if (!/^\d+(?:\.\d+)?$/.test(text)) return null;
    const amount = Number(text);
    return Number.isFinite(amount) && amount >= 0 ? amount : null;
}

/** True when an extraction produced at least one usable rate. */
export function hasRates(extracted: ExtractedRates): boolean {
    return (
        Object.keys(extracted.rates).length > 0 || extracted.perSecondUnattributed !== undefined
    );
}

/**
 * How many of an object's own fields hold a usable amount.
 *
 * A unit sibling licenses a value only when there is exactly one candidate, so a
 * pricing object stays readable (`{ value, unit }`) while an operational one carrying
 * a stray unit string cannot turn its counters into rates.
 */
function numericFieldCount(record: Record<string, unknown>): number {
    let count = 0;
    for (const value of Object.values(record)) {
        if (asAmount(value) !== null) count += 1;
    }
    return count;
}
