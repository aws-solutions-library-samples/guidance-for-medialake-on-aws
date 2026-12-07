/**
 * SEEDED PRICES — the last resort, and the only prices this repository contains.
 *
 * WHY THIS FILE EXISTS AT ALL
 * ---------------------------
 * Every other rate in this service is fetched from the API of the provider that
 * charges it, because a price committed to a repository is wrong the moment the
 * vendor moves it and nothing in the system can tell. That rule stands. This file
 * is a NARROW, DOCUMENTED exception for one situation and no other:
 *
 *   the provider PUBLISHES a price, and its own rate API does not expose it.
 *
 * The AWS Price List API carries no product for the thirteen Stability AI Image
 * Services, verified exhaustively: across all 1,388 Bedrock products in both the
 * `AmazonBedrock` and `AmazonBedrockFoundationModels` catalogs in us-east-1, the
 * only Stability listings are the four GENERATION models (Ultra, SD3.5 Large, SD3
 * Large, Core), none of which this account can invoke. AWS nevertheless documents a
 * per-generation price for all thirteen at https://aws.amazon.com/bedrock/pricing/.
 * Reporting them unpriced was not caution, it was a hole: four background-removal
 * calls hid $0.28, roughly eighteen times the entire reported spend at the time.
 *
 * WHAT KEEPS THIS FROM BECOMING A PRICE TABLE
 * -------------------------------------------
 * A seeded price is the WEAKEST source, not the strongest. Resolution order is
 * operator override, then the provider API, then a seed — so the day AWS publishes
 * one of these to the Price List, the API value takes over and the seed becomes
 * inert without anyone editing it. That is the opposite of an operator override,
 * which exists to SHADOW a provider API that is wrong, and therefore outranks it.
 *
 * `source` and `note` are REQUIRED by the type below, not optional as they are on an
 * operator override. A seeded number with no citation and no verification date is
 * indistinguishable from a guess, and the whole reason to distrust shipped prices is
 * that nobody can later tell which they are looking at.
 *
 * BEFORE ADDING AN ENTRY
 * ----------------------
 * Exhaust the provider's API first, and say in the entry where you looked. If the
 * API exposes the rate under a name that did not match, the fix is a slug alias in
 * `PRICING_SLUG_ALIASES`, not a number here. Ask also whether the gap is worth
 * reporting to the provider: the goal for every row in this file is to be deleted
 * once the API carries the price.
 */

import type { RawRate } from './pricing.js';

/**
 * A price this repository states because the provider's rate API does not.
 *
 * Deliberately NOT the full {@link PriceOverride} shape: no `effectiveTo`, no
 * variants and no tiers. A seed is a floor for a model that would otherwise report
 * nothing, and anything more expressive belongs in an operator override written
 * against live information rather than in a source file.
 */
export interface SeededPrice {
    providerModelId: string;
    /** Concrete region, or `*` where the provider prices worldwide. */
    region: string;
    /** Where the price is published. A URL, so the next reader can re-check it. */
    source: string;
    /** Why a seed was needed, and the date the price was read. */
    note: string;
    /** Inclusive ISO-8601 start of the window this rate applies to. */
    effectiveFrom: string;
    perImage?: RawRate;
    perAudioSecond?: RawRate;
    perVideoSecond?: RawRate;
    per1kRequests?: RawRate;
    inputPer1kTokens?: RawRate;
    outputPer1kTokens?: RawRate;
}

/** Date the Stability prices below were read from the AWS pricing page. */
const STABILITY_VERIFIED_ON = '2026-08-23';

/**
 * Regions the published Stability price table covers.
 *
 * The page states one table for Oregon, N. Virginia and Ohio. It is written out per
 * region rather than as `*` because that is exactly what the page claims — Bedrock
 * prices do vary by region, and a wildcard would assert worldwide coverage the
 * source does not support. A region absent here reports unpriced, which is correct:
 * we do not know its price.
 */
const STABILITY_REGIONS = ['us-east-1', 'us-west-2', 'us-east-2'] as const;

/**
 * Per-generation price for each Stability AI Image Service, in USD.
 *
 * Not one bundle rate: these span $0.03 to $0.60, a twentyfold spread, even though
 * AWS sells the thirteen as a single subscription.
 */
const STABILITY_IMAGE_SERVICE_PRICES: Readonly<Record<string, number>> = {
    'stability.stable-image-remove-background-v1:0': 0.07,
    'stability.stable-image-erase-object-v1:0': 0.07,
    'stability.stable-image-control-structure-v1:0': 0.07,
    'stability.stable-image-control-sketch-v1:0': 0.07,
    'stability.stable-image-style-guide-v1:0': 0.07,
    'stability.stable-image-search-replace-v1:0': 0.07,
    'stability.stable-image-inpaint-v1:0': 0.07,
    'stability.stable-image-search-recolor-v1:0': 0.07,
    'stability.stable-style-transfer-v1:0': 0.08,
    'stability.stable-conservative-upscale-v1:0': 0.4,
    'stability.stable-creative-upscale-v1:0': 0.6,
    'stability.stable-fast-upscale-v1:0': 0.03,
    'stability.stable-outpaint-v1:0': 0.06,
};

const STABILITY_SOURCE = 'https://aws.amazon.com/bedrock/pricing/ (Stability AI tab)';

// ─── Meta Model API ───────────────────────────────────────────────────

/** Date the Meta prices below were read from the Meta pricing page. */
const META_VERIFIED_ON = '2026-09-05';

const META_SOURCE = 'https://dev.meta.ai/docs/pricing-rate-limits';

/**
 * Why Meta is seeded rather than synced.
 *
 * Every surface an account API key can reach was checked and none publishes a rate.
 * `GET /v1/models` returns `{id, created, object, owned_by}` and nothing else — no
 * price field, no context window, no modality. There is no `/v1/pricing`, and the
 * model-retrieve endpoint returns the same thin shape as the list. Meta publishes
 * per-tier token prices, a per-image price and a per-hour audio price on its pricing
 * PAGE, which is a document for humans.
 *
 * So the choice is between seeding the published numbers and reporting every Meta
 * invocation unpriced. Unpriced is the wrong answer here for the same reason it was
 * for the Stability image services: Muse Spark is a chat model that will carry real
 * per-token volume, and a $0 line for the busiest path in the service is a hole, not
 * caution.
 */
const META_NOTE_SUFFIX =
    `Read ${META_VERIFIED_ON}. Meta Model API publishes no rate API — GET /v1/models ` +
    'returns only {id, created, object, owned_by} and there is no /v1/pricing — so this ' +
    'cannot be synced; delete this entry once one exists.';

/**
 * Meta prices worldwide, so the region is `*`.
 *
 * Unlike Bedrock, Meta Model API is a single global endpoint with no regional
 * selection and one published price list, so a per-region table would assert a
 * distinction the service does not have. This is the case the `region: '*'` form in
 * {@link SeededPrice} exists for.
 */
const META_REGION = '*';

/**
 * Muse Spark token rates, in USD per 1,000 tokens.
 *
 * Meta publishes per 1,000,000 tokens, so each figure here is that number divided by
 * a thousand. Written as the division rather than as a pre-computed decimal so the
 * published number stays legible against the source page and a transcription slip
 * cannot hide in a string of zeros.
 *
 * Two tiers, and they are 12x apart on input: Standard does not train on your data,
 * Contributor trades that permission for the discount. Pricing them the same would
 * over-report Contributor spend by more than an order of magnitude.
 */
const META_TEXT_TIERS: Readonly<
    Record<string, { inputPer1kTokens: number; outputPer1kTokens: number }>
> = {
    // Standard tier — muse-spark-1.3 / 1.2 / 1.1 share one price.
    'muse-spark-1.3': { inputPer1kTokens: 1.25 / 1000, outputPer1kTokens: 4.25 / 1000 },
    'muse-spark-1.2': { inputPer1kTokens: 1.25 / 1000, outputPer1kTokens: 4.25 / 1000 },
    'muse-spark-1.1': { inputPer1kTokens: 1.25 / 1000, outputPer1kTokens: 4.25 / 1000 },
    // Contributor tier — discounted in exchange for training permission.
    'muse-spark-1.3-contributor': {
        inputPer1kTokens: 0.1 / 1000,
        outputPer1kTokens: 0.2 / 1000,
    },
    'muse-spark-1.2-contributor': {
        inputPer1kTokens: 0.1 / 1000,
        outputPer1kTokens: 0.2 / 1000,
    },
};

/**
 * Every seeded Meta price.
 *
 * The cached-input rate ($0.15 per 1M Standard, $0.002 Contributor) is deliberately
 * NOT seeded: {@link SeededPrice} carries no cache field, and this service only
 * extracts cache counts from Bedrock's `providerMetadata` shape, so a Meta cached
 * prompt reports no cache usage to price. Adding a rate for a quantity nothing
 * measures would be dead weight; measuring it is the prerequisite, and that is a
 * separate change.
 */
const META_SEEDED_PRICES: readonly SeededPrice[] = [
    ...Object.entries(META_TEXT_TIERS).map(
        ([providerModelId, rates]): SeededPrice => ({
            providerModelId,
            region: META_REGION,
            inputPer1kTokens: rates.inputPer1kTokens,
            outputPer1kTokens: rates.outputPer1kTokens,
            source: META_SOURCE,
            note: `Muse Spark token pricing. ${META_NOTE_SUFFIX}`,
            effectiveFrom: `${META_VERIFIED_ON}T00:00:00Z`,
        }),
    ),
    {
        providerModelId: 'muse-image-1.0',
        region: META_REGION,
        // Flat per generated image, independent of prompt length, reasoning strength
        // or the tools the model uses — including its built-in web and image search,
        // which the page states is not charged separately.
        perImage: 0.01,
        source: META_SOURCE,
        note: `Muse Image flat per-image pricing. ${META_NOTE_SUFFIX}`,
        effectiveFrom: `${META_VERIFIED_ON}T00:00:00Z`,
    },
    {
        providerModelId: 'muse-voice-transcribe-1.0',
        region: META_REGION,
        // Published as $0.18 per HOUR of audio processed; this service bills audio by
        // the second, so it is converted here rather than at every read. Streaming and
        // non-streaming are priced the same.
        //
        // Written as the exact decimal rather than `0.18 / 3600`, which evaluates to
        // 0.000049999999999999996 — a binary-float artifact that was then stored, and
        // served by `GET /models/pricing/rates` as `per_second:
        // "0.000049999999999999996"`. A consumer pins whatever it is served onto a cost
        // fact, so the artifact propagated into other domains' records. 0.18/3600 is
        // exactly 0.00005, so nothing is lost by stating it.
        perAudioSecond: 0.00005,
        source: META_SOURCE,
        note: `Muse Voice Transcribe audio pricing ($0.18/hour = $0.00005/second). ${META_NOTE_SUFFIX}`,
        effectiveFrom: `${META_VERIFIED_ON}T00:00:00Z`,
    },
];

/**
 * Every seeded price, expanded per region.
 *
 * `effectiveFrom` is the verification date rather than the date AWS set the price,
 * which the page does not state. The consequence is deliberate: invocations recorded
 * before this date stay unpriced instead of being back-priced at a rate we cannot
 * prove applied to them.
 */
export const SEEDED_PRICES: readonly SeededPrice[] = [
    ...STABILITY_REGIONS.flatMap((region) =>
        Object.entries(STABILITY_IMAGE_SERVICE_PRICES).map(
            ([providerModelId, perImage]): SeededPrice => ({
                providerModelId,
                region,
                perImage,
                source: STABILITY_SOURCE,
                note:
                    `Read ${STABILITY_VERIFIED_ON}. The AWS Price List API publishes no product for ` +
                    'the Stability AI Image Services, so this cannot be synced; delete this entry ' +
                    'once it does.',
                effectiveFrom: `${STABILITY_VERIFIED_ON}T00:00:00Z`,
            }),
        ),
    ),
    ...META_SEEDED_PRICES,
];
