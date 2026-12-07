/**
 * Billing units — every quantity a model provider charges for, and the rate that
 * prices it. Pure functions, NO AWS SDK imports.
 *
 * WHY THE UNIT SET IS THIS LARGE
 * ------------------------------
 * Cost used to be one expression over two token fields. Tokens are the billing
 * unit for exactly one modality, and the three providers this service syncs bill
 * on nine more:
 *
 *   - Bedrock Claude and Nova charge CACHE-READ and CACHE-WRITE tokens at rates
 *     distinct from input tokens (roughly 0.1x and 1.25x). The service writes
 *     `providerMetadata.bedrock.cachePoint` itself, so this is not hypothetical:
 *     `infra/pricing-gateway.ts` refuses `CacheReadInputTokenCount-Units`
 *     specifically so a cache read is not billed at the full input rate — the rate
 *     is published, and before these units existed there was nowhere to put it.
 *   - Cohere Rerank on Bedrock charges PER QUERY, and many fal endpoints charge a
 *     flat fee per run. Neither consumes a token.
 *   - Bedrock Titan Image / Nova Canvas and most fal image endpoints charge per
 *     IMAGE; the fal FLUX family charges per MEGAPIXEL of output, so a 2 MP
 *     render costs twice a 1 MP one from the same endpoint; Fireworks charges
 *     SDXL-family generation per INFERENCE STEP.
 *   - Speech-to-text (fal Whisper, AWS Transcribe) charges per second of AUDIO,
 *     video generation and video understanding (Nova Reel, TwelveLabs Marengo and
 *     Pegasus) per second of VIDEO.
 *   - Text-to-speech charges per CHARACTER of input text.
 *   - fal and Fireworks bill many open-weight deployments by GPU time — per
 *     COMPUTE SECOND — which is unrelated to anything in the request.
 *   - AudioShake bills every task target in its own CREDITS, which it reports per
 *     target already rounded to whole minutes at the account's negotiated rate.
 *     A credit is a currency, not a quantity of work, and it is priced by an
 *     operator-set USD rate (`perCredit`) because AudioShake publishes none.
 *
 * A unit missing from this table is not a cosmetic gap. The quantity is either
 * dropped (spend under-reported) or multiplied by the wrong rate (spend reported
 * confidently and wrongly), and both are worse than reporting the amount unknown.
 *
 * UNITS ARE NOT VARIANTS
 * ----------------------
 * A unit is a quantity that can CO-OCCUR with the others inside one invocation: a
 * cached chat turn consumes input, output, and cache-read tokens together. A
 * VARIANT is a mutually exclusive choice of rate table for the whole invocation —
 * batch inference (half the on-demand token rate) or an image quality tier
 * (Titan standard vs premium, and by resolution). Conflating the two is what makes
 * a tiered image rate unrepresentable: the quantity is the same "1 image", only
 * the rate differs. See {@link resolveRateCard}.
 *
 * RATE GROUPS
 * -----------
 * `RATE_GROUP` maps each unit to the rate row that carries it. The group names are
 * the platform-wide cost dimensions in `shared_utilities.cost.CostDimension`
 * (Python), which is what `GET /models/pricing/rates` serves and what every other
 * domain pins onto its own cost facts. Units are how this service MEASURES;
 * groups are how the platform ASKS. Keeping the mapping here means the two cannot
 * drift into separate vocabularies.
 */

import type { ModelPricing, RateCard, UsageQuantities, UsageUnit } from './models.js';

/** Every billing unit, in the order reports and aggregates present them. */
export const USAGE_UNITS: readonly UsageUnit[] = [
    'inputTokens',
    'outputTokens',
    'speechInputTokens',
    'speechOutputTokens',
    'cacheReadTokens',
    'cacheWriteTokens',
    'images',
    'megapixels',
    'inferenceSteps',
    'audioSeconds',
    'videoSeconds',
    'characters',
    'computeSeconds',
    'outputs',
    'requests',
    'credits',
];

/**
 * Platform cost dimensions — the rate rows `GET /models/pricing/rates` serves.
 *
 * Mirrors `shared_utilities.cost.CostDimension`'s model-side members. A new group
 * here needs the matching member there, or a consumer can ask for a rate this
 * service cannot name.
 *
 * `model_credits` is the one exception, on purpose: it is NOT a platform dimension
 * and the rates route does not serve it. A credit is one provider's currency, so it
 * is priced in this domain and leaves it only as USD. Filing `credits` under an
 * existing row instead (`model_audio`) would hand a consumer a rate row with no
 * `per_second` in it, which `RatesClient` defaults to zero — a credits-billed model
 * priced as free in every other domain.
 */
export type RateGroup =
    | 'model_tokens'
    | 'model_images'
    | 'model_audio'
    | 'model_video'
    | 'model_characters'
    | 'model_compute'
    | 'model_outputs'
    | 'model_requests'
    | 'model_credits';

/** Which rate row carries each unit. */
export const RATE_GROUP: Readonly<Record<UsageUnit, RateGroup>> = {
    inputTokens: 'model_tokens',
    outputTokens: 'model_tokens',
    speechInputTokens: 'model_tokens',
    speechOutputTokens: 'model_tokens',
    cacheReadTokens: 'model_tokens',
    cacheWriteTokens: 'model_tokens',
    images: 'model_images',
    megapixels: 'model_images',
    inferenceSteps: 'model_images',
    audioSeconds: 'model_audio',
    videoSeconds: 'model_video',
    characters: 'model_characters',
    computeSeconds: 'model_compute',
    outputs: 'model_outputs',
    requests: 'model_requests',
    credits: 'model_credits',
};

/** The units belonging to a rate group, in report order. */
export function unitsInGroup(group: RateGroup): UsageUnit[] {
    return USAGE_UNITS.filter((unit) => RATE_GROUP[unit] === group);
}

/** The `RateCard` field that prices each unit. */
export const UNIT_RATE_FIELD: Readonly<Record<UsageUnit, keyof RateCard>> = {
    inputTokens: 'inputPer1kTokens',
    outputTokens: 'outputPer1kTokens',
    speechInputTokens: 'speechInputPer1kTokens',
    speechOutputTokens: 'speechOutputPer1kTokens',
    cacheReadTokens: 'cacheReadPer1kTokens',
    cacheWriteTokens: 'cacheWritePer1kTokens',
    images: 'perImage',
    megapixels: 'perMegapixel',
    inferenceSteps: 'perInferenceStep',
    audioSeconds: 'perAudioSecond',
    videoSeconds: 'perVideoSecond',
    characters: 'per1kCharacters',
    computeSeconds: 'perComputeSecond',
    outputs: 'perOutput',
    requests: 'per1kRequests',
    credits: 'perCredit',
};

/**
 * How many units one rate covers.
 *
 * 1,000 wherever the industry quotes per-thousand (tokens, characters, and
 * queries — Cohere Rerank is published per 1,000 queries), 1 for everything
 * quoted per single unit. Stated as data so the cost formula never special-cases
 * a unit, and so a rate's unit is written down exactly once.
 *
 * Per-SECOND is deliberate for audio and video even though providers quote per
 * minute: the rate is stored in the unit the invocation measures, so pricing is
 * one multiplication with no hidden factor of 60. A conversion that has to be
 * remembered gets applied twice or not at all. Divide a per-minute quote by 60
 * when entering the rate.
 *
 * A credit is priced per single credit: the provider has already applied its own
 * per-minute rate and rounding when it reported the count.
 */
export const UNIT_SCALE: Readonly<Record<UsageUnit, number>> = {
    inputTokens: 1000,
    outputTokens: 1000,
    speechInputTokens: 1000,
    speechOutputTokens: 1000,
    cacheReadTokens: 1000,
    cacheWriteTokens: 1000,
    images: 1,
    megapixels: 1,
    inferenceSteps: 1,
    audioSeconds: 1,
    videoSeconds: 1,
    characters: 1000,
    computeSeconds: 1,
    outputs: 1,
    requests: 1000,
    credits: 1,
};

/** The default billing mode — the rate table that applies when none is named. */
export const DEFAULT_VARIANT = 'on-demand';

/**
 * The rate table that applies to an invocation.
 *
 * Layered base ← tier ← mode, each overriding field by field rather than
 * replacing, so a `batch` row carrying only halved token rates still inherits the
 * model's image or audio rate instead of silently unpricing it, and a mode discount
 * applies on top of whichever tier was rendered.
 *
 * A mode the model has no table for falls through to the base card here and is
 * reported separately by {@link isKnownVariant} — the caller refuses it, because
 * that fallback is a batch job priced at on-demand rates. An unknown TIER falls
 * through legitimately: most endpoints price every tier the same.
 */
export function resolveRateCard(
    pricing: ModelPricing,
    conditions: { variant?: string; tier?: string } = {},
): RateCard {
    const tier = conditions.tier ? pricing.tiers?.[conditions.tier] : undefined;
    const variant =
        conditions.variant && conditions.variant !== DEFAULT_VARIANT
            ? pricing.variants?.[conditions.variant]
            : undefined;
    return { ...pricing, ...tier, ...variant };
}

/** Whether the model carries a rate table for this billing mode. */
export function isKnownVariant(pricing: ModelPricing, variant?: string): boolean {
    if (!variant || variant === DEFAULT_VARIANT) return true;
    return pricing.variants?.[variant] !== undefined;
}

/** Whether the model prices this output tier separately from its base rate. */
export function isKnownTier(pricing: ModelPricing, tier?: string): boolean {
    return tier !== undefined && pricing.tiers?.[tier] !== undefined;
}

/**
 * The rate for one unit, or null when the card has none.
 *
 * Non-finite is treated exactly as absent. A NaN rate reaches here whenever a
 * malformed override slips past `resolvePricing`, and multiplying by it yields
 * a NaN total that persists as a *present* cost — the "wrong number rather
 * than a missing one" outcome the pricing module exists to avoid. Negative is refused for the same reason: it
 * would silently reduce a tenant's total.
 */
export function rateFor(card: RateCard, unit: UsageUnit): number | null {
    const raw = card[UNIT_RATE_FIELD[unit]];
    if (typeof raw !== 'number' || !Number.isFinite(raw) || raw < 0) return null;
    return raw;
}

/** Every unit the card carries a usable rate for. */
export function pricedUnits(card: RateCard): UsageUnit[] {
    return USAGE_UNITS.filter((unit) => rateFor(card, unit) !== null);
}

/**
 * The units that actually have to be priced for this usage.
 *
 * A unit counts as billable only when it was measured AND non-zero. Both halves
 * matter:
 *   - an ABSENT quantity is not billable, so a chat model is never asked for a
 *     `perImage` rate it has no reason to carry;
 *   - a measured ZERO is not billable either, so a turn that produced no output
 *     tokens still prices, rather than reporting its input cost as unknown
 *     because an output rate happens to be missing.
 *
 * Non-finite and negative quantities are excluded here and reported by
 * {@link invalidQuantities}, so a provider returning garbage does not silently
 * poison a total.
 */
export function billableUnits(usage: UsageQuantities): UsageUnit[] {
    return USAGE_UNITS.filter((unit) => {
        const q = usage[unit];
        return typeof q === 'number' && Number.isFinite(q) && q > 0;
    });
}

/** Units the caller measured at all, zero included. */
export function measuredUnits(usage: UsageQuantities): UsageUnit[] {
    return USAGE_UNITS.filter((unit) => {
        const q = usage[unit];
        return typeof q === 'number' && Number.isFinite(q) && q >= 0;
    });
}

/**
 * Measured quantities that are not usable numbers (NaN, Infinity, negative).
 *
 * Reported rather than dropped: a negative duration or a NaN token count means
 * the provider response was misread, and pricing the invocation as though the
 * quantity were absent would hide the bug behind a plausible-looking total.
 */
export function invalidQuantities(usage: UsageQuantities): UsageUnit[] {
    return USAGE_UNITS.filter((unit) => {
        const q = usage[unit];
        return q !== undefined && (typeof q !== 'number' || !Number.isFinite(q) || q < 0);
    });
}

/** Cost of one unit at a known rate: quantity ÷ unit scale × rate. */
export function costForUnit(unit: UsageUnit, quantity: number, rate: number): number {
    return (quantity / UNIT_SCALE[unit]) * rate;
}

/**
 * Megapixels of an image, from its pixel dimensions.
 *
 * The fal FLUX family prices output by megapixel, so a request's own `size` is
 * the billable quantity and it is knowable before the image comes back. Returns
 * null for a size that is not two positive dimensions, because an invented
 * megapixel count is a wrong charge while an absent one reads as unmeasured.
 */
export function megapixelsOf(width: number, height: number): number | null {
    if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
        return null;
    }
    return (width * height) / 1_000_000;
}

/** Parse a `"1024x1024"` size string into megapixels, or null when unparseable. */
export function megapixelsOfSize(size: string | undefined): number | null {
    if (!size) return null;
    const match = /^\s*(\d+)\s*[x×]\s*(\d+)\s*$/i.exec(size);
    if (!match) return null;
    return megapixelsOf(Number(match[1]), Number(match[2]));
}

// ─── Reading a provider's own unit vocabulary ─────────────────────────
//
// Every rate this service holds is fetched from a provider API, and each provider
// states the unit its price is in with its own wording: AWS publishes "1K tokens"
// and "images", fal talks about megapixels and GPU seconds, Fireworks about steps
// and tokens per million. Interpreting that wording is what lets a rate be stored
// in the unit an invocation measures, instead of being dropped for lack of a
// parser — which is what happened to every non-token rate before this.

/** The family of unit a provider's price is quoted in. */
export type RateUnitFamily =
    | 'tokens'
    | 'images'
    | 'megapixels'
    | 'steps'
    | 'seconds'
    | 'computeSeconds'
    | 'characters'
    | 'outputs'
    | 'requests';

export interface ParsedRateUnit {
    family: RateUnitFamily;
    /**
     * How many units the published price covers — 1000 for "per 1K tokens",
     * 1,000,000 for "per 1M tokens", 60 for a per-minute duration. Applied so a
     * rate ends up in the scale the cost formula expects rather than in whichever
     * scale the provider happened to publish.
     */
    per: number;
}

/**
 * Interpret a provider's unit wording.
 *
 * Matched on substrings rather than an exact table because no two providers spell
 * these the same way. The fal vocabulary below is VERIFIED against its live pricing
 * API (`GET /v1/models/pricing`), which states one of: `megapixels`, `processed
 * megapixels`, `images`, `generations`, `audios`, `seconds`, `minutes`, `compute
 * seconds`, `1000 tokens`, `1m tokens`, `1000 characters`, `steps`, `units`.
 *
 * `units` is deliberately NOT interpreted. It is fal's generic billing unit and the
 * API does not say what one unit of a given endpoint is — `openai/gpt-image-2` is
 * "1 per unit" and `bytedance/seedance-2.0/image-to-video` is "0.014 per unit",
 * which cannot both be per image. Mapping it to a guess would price a real charge
 * by a unit the endpoint does not bill in; returning null leaves the model unpriced
 * and counted, which is the honest answer.
 *
 * A bare duration is likewise reported as `seconds` rather than guessed into audio
 * or video: the model's modalities decide that, and pricing a transcription at a
 * video rate would be a confident wrong number. Compute time is separable because
 * providers say so — fal's own `compute seconds`.
 */
export function parseRateUnit(text: string): ParsedRateUnit | null {
    // Separators become spaces FIRST, so a unit encoded in a key parses the same as
    // one written as prose. Without this, `\b1k\b` cannot match inside
    // `price_per_1k_tokens` — underscore is a word character, so there is no
    // boundary — and the rate is read as per-token instead of per-thousand: a
    // thousandfold overstatement of every text invocation.
    const u = text
        .trim()
        .toLowerCase()
        .replace(/[_\-.]+/g, ' ');
    if (!u) return null;

    const per = /\b1m\b|\bmillion\b|\bper m\b/.test(u)
        ? 1_000_000
        : /\b1k\b|\b1,?000\b|\bthousand\b/.test(u)
          ? 1000
          : 1;

    if (u.includes('token')) return { family: 'tokens', per };
    if (u.includes('megapixel') || u.includes('mpx') || /\bmp\b/.test(u)) {
        return { family: 'megapixels', per };
    }
    if (u.includes('image') || u.includes('frame')) return { family: 'images', per };
    if (u.includes('step') || u.includes('iteration')) return { family: 'steps', per };
    if (u.includes('char')) return { family: 'characters', per };
    if (u.includes('second') || u.includes('minute') || u.includes('hour')) {
        // Duration rates are stored per second, so a per-minute or per-hour quote is
        // converted here and no consumer has to remember a factor of 60.
        const seconds = u.includes('minute') ? 60 : u.includes('hour') ? 3600 : 1;
        const compute = u.includes('gpu') || u.includes('compute') || u.includes('billable time');
        return { family: compute ? 'computeSeconds' : 'seconds', per: per * seconds };
    }
    // A unit that is EXACTLY "video" is a per-SECOND price, not a price per clip. That
    // reading is not inferred from the word: AWS bills Nova Reel with unit `video` at
    // $0.08 and its pricing page states "$0.08 per second of video generated" for the
    // same model. Matched exactly rather than by word, because a compound unit like
    // "Videos Processed" or "Input Videos" reads far more naturally as a COUNT, and
    // pricing a 30-second clip per second when it is billed per video would be thirty
    // times wrong. An unrecognized unit reports unpriced, which is the safe direction.
    // Checked after the duration branch so "video seconds" takes that one instead.
    if (u === 'video' || u === 'videos') return { family: 'seconds', per };
    // Per produced artifact. Checked AFTER the duration branch so "audio seconds"
    // stays a duration and only a bare `audios` counts as an output.
    if (u.includes('generation') || /\baudios?\b/.test(u) || u.includes('output')) {
        return { family: 'outputs', per };
    }
    if (
        u.includes('quer') ||
        u.includes('request') ||
        u.includes('invocation') ||
        u.includes('call') ||
        u.includes('run') ||
        // A rerank model's billing unit: Cohere states "price per 1 search unit", one
        // unit being one query against up to 100 documents. It is a request under
        // another name, and unrecognized it left the model unpriced.
        u.includes('search unit')
    ) {
        return { family: 'requests', per };
    }
    return null;
}

/** Which side of a token price a provider is quoting. */
export type TokenSide =
    | 'input'
    | 'output'
    | 'speechInput'
    | 'speechOutput'
    | 'cacheRead'
    | 'cacheWrite';

/**
 * Read the token side out of a provider's own label.
 *
 * Cache sides are checked FIRST because their labels contain the input/output
 * words too (`CacheReadInputTokenCount`, `cached_input_tokens`) — matching the
 * plain side first would price a cache read at the full input rate, roughly ten
 * times its real cost.
 */
export function parseTokenSide(text: string): TokenSide | undefined {
    const u = text.toLowerCase();
    // Every spelling the sources use, INCLUDING the hyphenated one. The AWS Price
    // List writes `cache-read-input-token-count` / `cache-write-input-token-count`,
    // which matched none of the concatenated/underscore/space forms and therefore
    // fell through to the `input` branch below. That filed a cache price as the
    // model's INPUT rate: Nova Pro's $0 cache-write zeroed its prompt cost
    // entirely, and Nova Micro's cache-read priced prompts at a quarter of the real
    // rate. A cache rate reaching the input field is a WRONG charge rather than a
    // missing one, so the spellings are enumerated rather than pattern-guessed.
    if (
        u.includes('cacheread') ||
        u.includes('cache_read') ||
        u.includes('cache read') ||
        u.includes('cache-read')
    ) {
        return 'cacheRead';
    }
    if (
        u.includes('cachewrite') ||
        u.includes('cache_write') ||
        u.includes('cache write') ||
        u.includes('cache-write')
    ) {
        return 'cacheWrite';
    }
    // "cached input" is how several providers spell a cache READ.
    if (u.includes('cached')) return 'cacheRead';

    // SPEECH tokens are read before the generic sides, because their usagetypes also
    // contain "input" and "output" — `USE1-NovaSonic-speech-input-tokens` would
    // otherwise be filed as ordinary input and either overwrite the text rate or be
    // overwritten by it, depending on which product the Price List yielded last. The
    // two are not interchangeable: Nova Sonic charges $0.0034 per 1K for speech input
    // against $0.00006 for text, so picking the wrong one is a 57x error.
    //
    // The modality must sit ADJACENT to the side, as AWS writes it. Matching a bare
    // "speech" anywhere in the string instead swept up any model whose NAME contains
    // the word — `SomeSpeechModel-input-tokens` and fal's `speech-to-text` endpoints
    // both read as speech — which would move a text model's rates into the speech
    // fields and leave its base card with no token rate at all.
    const speechSide = /speech[-_ ]?(input|output)/.exec(u);
    if (speechSide) return speechSide[1] === 'output' ? 'speechOutput' : 'speechInput';

    if (u.includes('output') || u.includes('completion') || u.includes('generated')) return 'output';
    if (u.includes('input') || u.includes('prompt')) return 'input';
    return undefined;
}

/** Rate fields for each token side. */
const TOKEN_FIELD: Readonly<Record<TokenSide, keyof RateCard>> = {
    input: 'inputPer1kTokens',
    output: 'outputPer1kTokens',
    speechInput: 'speechInputPer1kTokens',
    speechOutput: 'speechOutputPer1kTokens',
    cacheRead: 'cacheReadPer1kTokens',
    cacheWrite: 'cacheWritePer1kTokens',
};

/**
 * The rate field a parsed unit belongs in, plus the scale that field is defined
 * in — or null when the unit cannot be filed.
 *
 * A token price with no side is unusable rather than approximate: charging an
 * output rate as input is a wrong number, not a partial one. A bare duration is
 * likewise unfiled here and returned as `seconds` for the caller to attribute
 * from the model's modalities.
 */
export function rateFieldFor(
    parsed: ParsedRateUnit,
    side?: TokenSide,
): { field: keyof RateCard | 'perSecondUnattributed'; scale: number } | null {
    switch (parsed.family) {
        case 'tokens':
            return side ? { field: TOKEN_FIELD[side], scale: 1000 } : null;
        case 'images':
            return { field: 'perImage', scale: 1 };
        case 'megapixels':
            return { field: 'perMegapixel', scale: 1 };
        case 'steps':
            return { field: 'perInferenceStep', scale: 1 };
        case 'characters':
            return { field: 'per1kCharacters', scale: 1000 };
        case 'requests':
            return { field: 'per1kRequests', scale: 1000 };
        case 'computeSeconds':
            return { field: 'perComputeSecond', scale: 1 };
        case 'outputs':
            return { field: 'perOutput', scale: 1 };
        case 'seconds':
            return { field: 'perSecondUnattributed', scale: 1 };
    }
}

/**
 * Convert a published price into the scale its rate field is defined in:
 * (price × units the field covers) ÷ units the price covers.
 *
 * Multiplied before divided: `3.30 / 1_000_000 * 1000` is 0.0032999999999999995 in
 * IEEE doubles while `3.30 * 1000 / 1_000_000` is 0.0033, and the stored rate is
 * compared and displayed as a number.
 */
export function toFieldScale(price: number, parsed: ParsedRateUnit, scale: number): number {
    return (price * scale) / parsed.per;
}

/**
 * Which unit to RECORD for a produced artifact, given the model's rate card.
 *
 * An image endpoint priced per image and one priced per generation measure the same
 * event — n artifacts came back — but they bill on different units, and recording
 * BOTH would make the model report `UNPRICED_UNIT` for whichever one its card does
 * not carry. So the caller records the unit the provider actually bills on, which it
 * can only know from the card.
 *
 * fal states both wordings for image work (`images` for most, `generations` for the
 * Bria endpoints) and `audios` for generated audio, so this is not hypothetical.
 * Defaults to `images` when the card prices neither, because an unpriced image job
 * should still record a quantity a reader recognises.
 */
export function outputUnitFor(card: RateCard): 'images' | 'outputs' {
    if (rateFor(card, 'images') !== null) return 'images';
    if (rateFor(card, 'outputs') !== null) return 'outputs';
    return 'images';
}

/**
 * The subset of `candidates` this card actually prices.
 *
 * Used to declare `expected` from what a model bills on rather than from what a
 * caller happened to measure: an image endpoint may be priced per image, per
 * megapixel (fal FLUX) or per generation, and declaring the wrong one reports a
 * priceable invocation as unknown. Returns an empty list when the card prices none of
 * them, which the caller turns into an honest unknown by declaring its default.
 */
export function pricedAmong(
    card: RateCard,
    candidates: readonly UsageUnit[],
): UsageUnit[] {
    return candidates.filter((unit) => rateFor(card, unit) !== null);
}

/**
 * Add up usage across attempts, preserving the measured/unmeasured distinction.
 *
 * Retries bill. A transcription that processed 90 seconds of audio and then
 * succeeded on a second attempt was charged for both passes, so quantities are
 * summed — mirroring `accumulateCosts`, which has always summed per-attempt costs
 * for the same reason.
 *
 * A unit stays ABSENT unless at least one attempt measured it, so summing does
 * not manufacture a zero measurement that no provider reported.
 */
export function sumUsage(usages: readonly UsageQuantities[]): UsageQuantities {
    const total: UsageQuantities = {};
    for (const unit of USAGE_UNITS) {
        let sum: number | null = null;
        for (const usage of usages) {
            const q = usage[unit];
            if (typeof q === 'number' && Number.isFinite(q)) sum = (sum ?? 0) + q;
        }
        if (sum !== null) total[unit] = sum;
    }
    return total;
}
