/**
 * Model pricing resolution — pure functions, NO AWS SDK imports.
 *
 * EVERY RATE COMES FROM A PROVIDER API. NOTHING IS SHIPPED.
 * --------------------------------------------------------
 * There is no curated table and no seeded price file in this service. Rates are
 * discovered from each provider's own API during catalog sync — AWS Price List for
 * Bedrock (`infra/pricing-gateway.ts`), the fal models API
 * (`infra/fal-pricing.ts`), the Fireworks models API
 * (`infra/fireworks-pricing.ts`) — and a model the provider does not price is left
 * UNPRICED, which the cost calculator reports as an explicit unknown.
 *
 * A rate compiled in, or shipped as seed data, is a rate that:
 *   - needs a deploy to correct;
 *   - is wrong the moment the vendor moves it, with nothing to detect that;
 *   - cannot differ per region, though Bedrock's do;
 *   - and reads as authoritative long after it stopped being true.
 * A published price copied into this repository is the same problem wearing a JSON
 * extension. Unpriced is a state every tier here already carries and reports
 * honestly; a stale number is not.
 *
 * Two resolution sources remain, in precedence order:
 *   1. PRICE OVERRIDES — `PRICE_OVERRIDE#` records, written through the admin API
 *      by an operator. These are DATA, not shipped content: the table starts empty
 *      and an override exists only where a human deliberately corrected or
 *      supplemented what a provider's API says. Region-scoped and effective-windowed,
 *      so a scheduled change activates itself.
 *   2. PROVIDER API rates for everything else.
 *   3. REPOSITORY SEEDS — `PRICE_SEED#` records hydrated from `domain/price-seed.ts`,
 *      consulted ONLY when the provider API yielded nothing. The one place this
 *      repository states a price, for the one case that needs it: a rate the provider
 *      publishes but does not expose through its rate API. Weakest on purpose — when
 *      the API starts carrying the rate, the seed stops being read without anyone
 *      editing it. See that file before adding an entry; a seed is a last resort.
 *
 * WHY AN OVERRIDE STILL EXISTS AT ALL
 * -----------------------------------
 * Not to hold prices this repo ships, but because a provider API can be wrong,
 * lag a public price change, or omit a model entirely — and when it does, the fix
 * must be a write rather than a release. It is the escape hatch, not the source.
 *
 * `resolvePricing` merges the two sources; `pricingChanged` drives change-only
 * writes during catalog sync so identical pricing is never re-logged.
 */

import type { ModelPricing, PricingSource, RateCard } from './models.js';
import { UNIT_RATE_FIELD, USAGE_UNITS } from './cost-units.js';

/** A rate as an operator writes it: a decimal string, or a number. */
export type RawRate = string | number;

/** Every rate field a card can carry. */
export type RateField = keyof RateCard;

/**
 * All rate fields, derived from the unit table so a new unit cannot be added
 * without becoming settable by an operator. A field the parser does not know is a
 * rate that can be written and never read.
 */
export const RATE_FIELDS: readonly RateField[] = USAGE_UNITS.map((unit) => UNIT_RATE_FIELD[unit]);

/** The token pair, validated together rather than field by field. */
const TOKEN_PAIR: readonly RateField[] = ['inputPer1kTokens', 'outputPer1kTokens'];

/** A USD per-1K-token rate pair. */
export interface RatePair {
    inputPer1kTokens: number;
    outputPer1kTokens: number;
}

/**
 * A rate fetched from a provider's API, with provenance.
 *
 * Keyed by the provider's own identifier for the model. For Bedrock that is a
 * normalized slug, because AWS names the same model several ways across two price
 * catalogs (see {@link pricingSlug}); for fal and Fireworks it is the exact
 * endpoint id or resource name, which are stable strings the catalog stores
 * verbatim. `resolvePricing` tries the exact id first and the slug second, so both
 * keyspaces work without a caller knowing which provider it is holding.
 */
export interface ProviderRate {
    /** On-demand rates for every unit the provider published for this model. */
    rates: RateCard;
    /** Rate tables for mutually exclusive conditions the provider names (`batch`). */
    variants?: Record<string, RateCard>;
    /**
     * Rate tables for OUTPUT tiers the provider prices separately, keyed by tier.
     *
     * Distinct from `variants`, which are billing modes for the same output. Nova
     * Canvas charges by resolution and quality — `1024-standard` $0.04,
     * `1024-premium` and `2048-standard` $0.06, `2048-premium` $0.08 — so a single
     * `perImage` cannot represent it. Carrying only one of the four would price
     * three of them wrong with full confidence.
     */
    tiers?: Record<string, RateCard>;
    /**
     * A per-second rate whose wording did not say audio or video.
     *
     * Kept unattributed rather than guessed. `attributeSeconds` assigns it from the
     * model's own output modalities, which is knowledge the gateway does not have —
     * and pricing a transcription at a video rate would be a confident wrong number.
     */
    perSecondUnattributed?: number;
    /**
     * Which API produced this rate. Stamped by the gateway that fetched it, because
     * only it knows — and a total that cannot say where its rate came from is one
     * nobody can check against a bill.
     */
    source?: PricingSource;
    /** Provider-published effective date for the rate, where one is given. */
    effectiveDate?: string;
    /** Provider-published dataset version, where one is given. */
    version?: string;
}

/**
 * Assign an unattributed per-second rate to audio or video from the model's
 * output modalities.
 *
 * Duration rates are published per second with no consistent statement of WHICH
 * duration, and the two are not interchangeable: a video model's rate is often an
 * order of magnitude above a transcription's. The model's modalities are the
 * evidence, so a model that outputs (or consumes) exactly one of the two gets the
 * rate; one that does both — a speech-to-speech or audio-video model — gets
 * neither, and the rate is dropped rather than assigned to a coin flip.
 */
export function attributeSeconds(
    perSecond: number,
    modalities: readonly string[],
): Pick<RateCard, 'perAudioSecond' | 'perVideoSecond'> {
    const lower = modalities.map((m) => m.toLowerCase());
    const video = lower.includes('video');
    const audio = lower.includes('audio') || lower.includes('speech');
    if (video === audio) return {}; // both, or neither: not attributable
    return video ? { perVideoSecond: perSecond } : { perAudioSecond: perSecond };
}


const CURRENCY = 'USD';

/**
 * Strip context-window / profile suffixes (e.g. ":0:200k", ":48k", ":mm") to
 * get the base providerModelId used as the curated key. The model version
 * segment (e.g. "-v1:0") is preserved.
 */
export function baseProviderModelId(providerModelId: string): string {
    return providerModelId.replace(/:(?:\d+k|mm)$/i, '');
}

/**
 * Normalize a providerModelId to a compact slug for fuzzy Price List matching
 * (provider prefix, version/date suffixes, and separators removed).
 * e.g. "anthropic.claude-3-haiku-20240307-v1:0" -> "claude3haiku".
 *
 * Leading dot-segments are dropped while they NAME a vendor or a cross-region
 * routing prefix, and no further. Bedrock addresses cross-region inference with a
 * routing prefix — `us.anthropic.claude-…`, `eu.anthropic.claude-…` — so more than
 * one segment has to go; but dropping everything up to the LAST dot (the previous
 * behaviour) destroyed every id whose VERSION contains a dot. `deepseek.v3.2`
 * became `2`, `zai.glm-4.7` became `7`, `minimax.minimax-m2.1` became `1`. Those
 * are not just misses: such slugs are short enough to collide with each other, so
 * one model could be priced at another's rate. A miss is invisible too — it
 * resolves as no-rate-known, and the invocation is recorded unpriced and never
 * appears in a cost total.
 */
export function pricingSlug(providerModelId: string): string {
    let s = providerModelId.toLowerCase();
    s = s.replace(/:.*$/, ''); // drop ":0", ":200k"
    // Strip vendor / cross-region routing segments, leaving the model name — which
    // may itself contain dots as version punctuation.
    for (;;) {
        const dot = s.indexOf('.');
        if (dot <= 0) break;
        const head = s.slice(0, dot);
        if (!VENDOR_WORDS.has(head) && !REGION_PREFIXES.has(head)) break;
        s = s.slice(dot + 1);
    }
    s = s.replace(/-\d{8}/, ''); // drop date stamp "-20240307"
    s = s.replace(/-v\d+(\.\d+)?$/, ''); // drop "-v1", "-v1.0"
    s = s.replace(/-instruct$/, ''); // drop "-instruct"
    // A trailing ".0" is punctuation, not a version: the Price List spells Nova 2
    // Lite `nova2.0lite` while the model id spells it `nova-2-lite`.
    s = s.replace(/(\d)\.0(?=[^\d]|$)/g, '$1');
    s = s.replace(/[-.]/g, ''); // remove separators
    return s;
}

/**
 * Cross-region inference routing prefixes that may lead a Bedrock model id.
 *
 * Held separately from {@link VENDOR_WORDS} because they are a ROUTING choice
 * rather than a vendor, and a model addressed through one is the same model at
 * the same rate.
 */
export const REGION_PREFIXES: ReadonlySet<string> = new Set([
    'us',
    'us-gov',
    'eu',
    'apac',
    'jp',
    'au',
    'ca',
    'in',
    // The global cross-Region profile: same model, same rate card (AWS publishes the
    // global rate as a `_Global` usagetype of the same product).
    'global',
]);

/**
 * Vendor words that may lead a Marketplace `servicename`.
 *
 * Exported so the Price List gateway strips exactly what {@link pricingSlug}
 * strips from a model id. The two slug functions have to agree or Marketplace
 * rates land in a keyspace nothing reads.
 */
export const VENDOR_WORDS: ReadonlySet<string> = new Set([
    'ai21',
    'amazon',
    'anthropic',
    'cohere',
    'deepseek',
    'google',
    'luma',
    'meta',
    'minimax',
    'mistral',
    'moonshot',
    'moonshotai',
    'nvidia',
    'openai',
    'qwen',
    'stability',
    'twelvelabs',
    'writer',
    'xai',
    'zai',
]);

/**
 * Model ids AWS prices under a name that shares no normalizable root with the id,
 * mapped to the slug the Price List actually uses.
 *
 * Keyed by the model id with any `:` suffix removed — NOT by the computed slug.
 * Titan Embed Text v1 and v2 both normalize to `titanembedtext` (the `-vN` suffix
 * is version noise everywhere else), yet AWS charges $0.0001 and $0.00002 per 1K
 * for them. A slug-keyed alias could not tell them apart and would have priced v2
 * at five times its real rate.
 *
 * These are NAMES, not prices: the rate still comes from the provider's API on
 * every sync, so an alias cannot go stale the way a shipped price would. Each entry
 * exists because normalization cannot bridge the gap without a rule that breaks
 * other models — "embed" versus "embedding" with the version moved
 * (`titan-embed-text-v2` is listed `TitanEmbeddingV2-Text`), a vendor word that is a
 * namespace in the id but a hyphen word in the usagetype (`deepseek.r1` versus
 * `deepseek-r1`), or a release date the listing omits (`mistral-large-2402` is
 * listed `MistralLarge`).
 *
 * Verified against the live us-east-1 Price List: every target is a slug the
 * catalog actually supplies.
 */
export const PRICING_SLUG_ALIASES: Readonly<Record<string, string>> = {
    // Titan embeddings — "embed" in the id, "embedding(s)" in the listing, and the
    // version moves position. The rates differ per version, so each is explicit.
    'amazon.titan-embed-text-v1': 'titanembeddingsg1text',
    'amazon.titan-embed-text-v2': 'titanembeddingv2text',
    'amazon.titan-embed-image-v1': 'titanembeddingsg1',
    'amazon.titan-embed-g1-text-02': 'titanembeddingsg1text',
    // Nova multimodal embeddings, listed without the version.
    'amazon.nova-2-multimodal-embeddings-v1': 'novamultimodalembeddings',
    // AWS puts the generation number AFTER the family for Sonic (`NovaSonic2.0`) but
    // BEFORE it in the model id (`nova-2-sonic`) — and the other way round for Lite,
    // where the usagetype is `nova2.0lite` and matches without help.
    'amazon.nova-2-sonic-v1': 'novasonic2',
    // Cohere lists by marketing name and drops the version the id carries.
    'cohere.embed-english-v3': 'embed3modelenglish',
    'cohere.embed-multilingual-v3': 'embedmodel3multilingual',
    'cohere.embed-v4': 'embed4model',
    'cohere.rerank-v3-5': 'rerank',
    // Vendor word is a namespace in the id, a hyphen word in the usagetype.
    'deepseek.r1-v1': 'deepseekr1',
    // Mistral's dated releases are listed undated.
    'mistral.mistral-large-2402-v1': 'mistrallarge',
    'mistral.mistral-small-2402-v1': 'mistralsmall',
    // OpenAI's OSS ids carry a release number the listing omits.
    'openai.gpt-oss-120b-1': 'gptoss120b',
    'openai.gpt-oss-20b-1': 'gptoss20b',
    // TwelveLabs drops the trailing ".0" of the version.
    'twelvelabs.marengo-embed-3-0-v1': 'marengoembed3',
};

/**
 * The slugs to try for a model id, best first.
 *
 * The model's own normalized slug comes first, so an alias can only fill a gap and
 * can never shadow a rate AWS publishes under the model's real name.
 */
export function pricingSlugCandidates(providerModelId: string): string[] {
    const slug = pricingSlug(providerModelId);
    const alias = PRICING_SLUG_ALIASES[providerModelId.toLowerCase().replace(/:.*$/, '')];
    return alias && alias !== slug ? [slug, alias] : [slug];
}

/** Wildcard region: an override that applies wherever no regional row exists. */
export const ANY_REGION = '*';

/**
 * An operator-maintained rate, stored as data rather than compiled in.
 *
 * Rates are strings so a decimal rate survives JSON and DynamoDB without
 * passing through a float, which is where precision quietly dies.
 *
 * A row carries the rates for the units its model actually bills, and nothing
 * else. An image model carries `perImage` and no token rate at all, because a
 * token rate of 0 on an image model is not "no token rate" — it is the claim that
 * its tokens are free, which `get-rates` would then serve to another domain to pin
 * onto a cost fact.
 */
export interface PriceOverride {
    providerModelId: string;
    /** A concrete region, or {@link ANY_REGION}. Regional rows win. */
    region: string;
    /**
     * Per-unit rates. Supply the token PAIR together or not at all: half a pair
     * prices prompts while silently dropping completions, which is a plausible
     * total that is simply too small.
     */
    inputPer1kTokens?: RawRate;
    outputPer1kTokens?: RawRate;
    cacheReadPer1kTokens?: RawRate;
    cacheWritePer1kTokens?: RawRate;
    perImage?: RawRate;
    perMegapixel?: RawRate;
    perInferenceStep?: RawRate;
    /**
     * Per SECOND of audio / video, even where the provider quotes per minute (AWS
     * Transcribe, TwelveLabs Marengo and Pegasus all do) — divide by 60. Stored in
     * the unit the invocation measures so pricing stays one multiplication with no
     * hidden conversion.
     */
    perAudioSecond?: RawRate;
    perVideoSecond?: RawRate;
    per1kCharacters?: RawRate;
    perComputeSecond?: RawRate;
    per1kRequests?: RawRate;
    /**
     * USD per provider CREDIT (AudioShake). The provider publishes no USD rate —
     * credit prices are negotiated per account — so an override is the ONLY source
     * of this rate. Until one exists, a credits-billed invocation prices as unknown.
     */
    perCredit?: RawRate;
    /**
     * Rate tables for a BILLING MODE, each overriding this row's rates field by
     * field. `batch` for batch inference (half the on-demand token rate). Strict at
     * pricing time: an invocation under a mode with no table reports unknown.
     */
    variants?: Record<string, Partial<Record<RateField, RawRate>>>;
    /**
     * Rate tables for an OUTPUT TIER (`standard-1024x1024`, `premium-1024x1024`).
     * Best-effort at pricing time: most endpoints charge one rate for every tier, so
     * an absent table means the row's base rate applies.
     */
    tiers?: Record<string, Partial<Record<RateField, RawRate>>>;
    currency?: string;
    /** Inclusive ISO-8601 start of the window this rate applies to. */
    effectiveFrom: string;
    /** Exclusive ISO-8601 end, or absent for "until superseded". */
    effectiveTo?: string;
    source?: string;
    note?: string;
}

/**
 * Pick the override that applies to a model in a region at a point in time.
 *
 * Precedence, in order:
 *   1. an exact-region row beats a wildcard row, because a region-specific
 *      correction exists precisely to shadow the global rate;
 *   2. among equally specific rows, the latest `effectiveFrom` that has already
 *      started wins, which is what makes a future-dated rate activate itself.
 *
 * Rows whose window has not opened or has already closed are ignored, so
 * scheduling a price change is a write rather than a calendar reminder.
 */
export function resolveOverride(
    overrides: readonly PriceOverride[],
    providerModelId: string,
    region: string,
    at: string = new Date().toISOString(),
): PriceOverride | null {
    const base = baseProviderModelId(providerModelId);
    const applicable = overrides.filter(
        (o) =>
            baseProviderModelId(o.providerModelId) === base &&
            (o.region === region || o.region === ANY_REGION) &&
            o.effectiveFrom <= at &&
            (o.effectiveTo === undefined || at < o.effectiveTo),
    );
    if (applicable.length === 0) return null;

    applicable.sort((a, b) => {
        if (a.region !== b.region) return a.region === ANY_REGION ? 1 : -1;
        return a.effectiveFrom < b.effectiveFrom ? 1 : -1;
    });
    return applicable[0];
}

/**
 * A single override rate as a usable number, or `null` when it is not one.
 *
 * `Number()` alone is not enough on either end: `Number('abc')` is NaN, and
 * `Number('')` is 0 — so an ABSENT rate would price the model as free, which is a
 * wrong number rather than a missing one. Both must read as "no rate known".
 */
function overrideRate(raw: RawRate | undefined): number | null {
    if (raw === null || raw === undefined) return null;
    if (typeof raw === 'string' && raw.trim() === '') return null;
    const value = Number(raw);
    return Number.isFinite(value) && value >= 0 ? value : null;
}

/** True when the operator supplied a value for this field at all. */
function isSupplied(raw: RawRate | undefined): boolean {
    return raw !== null && raw !== undefined;
}

/** Raised for a rate an operator meant to set but wrote unusably. */
class MalformedRate extends Error {}

/**
 * Parse every supplied rate on a card-shaped source into a `RateCard`.
 *
 * A supplied-but-unusable rate throws rather than being skipped: an override
 * exists to SHADOW the published rate, so quietly pricing at the rate an operator
 * declared wrong — or at NaN, which persists as a *present* cost — is worse than
 * reporting the amount unknown.
 *
 * The token pair is validated together. A row supplying one half prices prompts
 * and drops completions, which is a total that looks right and is not; a row
 * supplying NEITHER is not incomplete, it is an image or media model whose tokens
 * are not a quantity that exists.
 */
function parseRateCard(source: Partial<Record<RateField, RawRate>>): RateCard {
    const card: Record<string, number> = {};
    for (const field of RATE_FIELDS) {
        const raw = source[field];
        if (!isSupplied(raw)) continue;
        const value = overrideRate(raw);
        if (value === null) throw new MalformedRate(field);
        card[field] = value;
    }

    const tokenHalves = TOKEN_PAIR.filter((field) => isSupplied(source[field]));
    if (tokenHalves.length === 1) throw new MalformedRate(tokenHalves[0]);

    return card as RateCard;
}

/** Whether a card carries at least one usable rate. */
function hasAnyRate(card: RateCard): boolean {
    return RATE_FIELDS.some((field) => card[field] !== undefined);
}

/**
 * Parse an override's named rate tables (billing modes or output tiers), or
 * undefined when it declares none.
 *
 * Each table is validated exactly like the base card, so a mis-typed batch rate
 * makes the whole row read as no-rate-known rather than leaving a batch job priced
 * at the on-demand rate — double the truth, and silent.
 *
 * An EMPTY table is dropped rather than kept: a name with no rates behind it would
 * satisfy `isKnownVariant` and then price every unit as unpriced, which is a worse
 * answer than "this model has no batch rate".
 */
function parseRateTables(
    source: Record<string, Partial<Record<RateField, RawRate>>> | undefined,
): Record<string, RateCard> | undefined {
    if (!source) return undefined;
    const parsed: Record<string, RateCard> = {};
    for (const [name, rates] of Object.entries(source)) {
        const card = parseRateCard(rates);
        if (hasAnyRate(card)) parsed[name] = card;
    }
    return Object.keys(parsed).length > 0 ? parsed : undefined;
}

/**
 * Resolve a model's current rate: override first (authoritative), then the
 * Price List fill-in. Returns null when no rate is known, so cost is recorded
 * as unknown rather than as a wrong number or a silent zero.
 *
 * @param priceList Price List rates keyed by compact slug (see pricingSlug).
 * @param options Region and override data. Omitting `overrides` disables the
 *   override source entirely, which is only correct in tests.
 */
/**
 * Fill rate fields the tier tables state but the base card does not.
 *
 * A model may publish tiered prices without one for the tier chosen as its base —
 * Nova Canvas happens to publish `1024-standard`, but nothing guarantees the next
 * tiered model will. Without this the base card resolves EMPTY, so an invocation that
 * names no tier reports `UNPRICED_UNIT` while the rates sit in the tier tables unread.
 *
 * The CHEAPEST tier seeds each gap, and a field the base card already states is never
 * touched. Erring downward matches the reason an entry price is the base at all: a
 * total below the bill is a discrepancy to investigate, one above it is a refund
 * request. Applied here rather than in a gateway so it covers every source — provider
 * API, operator override and repository seed alike.
 */
function fillFromCheapestTier(card: ModelPricing, tiers: Record<string, RateCard> | undefined): void {
    const target = card as unknown as Record<string, number | undefined>;
    const cheapest: Record<string, number> = {};
    for (const table of Object.values(tiers ?? {})) {
        for (const [field, value] of Object.entries(table)) {
            if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) continue;
            if (cheapest[field] === undefined || value < cheapest[field]) cheapest[field] = value;
        }
    }
    for (const [field, value] of Object.entries(cheapest)) {
        if (target[field] === undefined) target[field] = value;
    }
}

export function resolvePricing(
    providerModelId: string,
    priceList: Record<string, ProviderRate>,
    options: {
        /**
         * The Region the rate is resolved for. Required: the Price List is fetched per
         * Region, so a rate resolved from it belongs to exactly this one.
         */
        region: string;
        overrides?: readonly PriceOverride[];
        /**
         * Prices this repository states because the provider's API does not expose
         * them (see `domain/price-seed.ts`).
         *
         * Consulted ONLY after the provider API returns nothing, which is what makes
         * a seed a last resort rather than a shipped price table: the day the provider
         * publishes the rate, the API value takes over and the seed goes inert without
         * anyone editing it. An operator override is the opposite — it exists to
         * shadow an API that is wrong, so it is consulted first.
         */
        seeds?: readonly PriceOverride[];
        at?: string;
        /**
         * The model's modalities, used only to attribute a per-second rate the
         * Price List published without saying whether it is audio or video.
         */
        modalities?: readonly string[];
    },
): ModelPricing | null {
    const { region, overrides = [], at } = options;
    const override = resolveOverride(overrides, providerModelId, region, at);
    if (override) {
        let card: RateCard;
        let variants: Record<string, RateCard> | undefined;
        let tiers: Record<string, RateCard> | undefined;
        try {
            card = parseRateCard(override);
            variants = parseRateTables(override.variants);
            tiers = parseRateTables(override.tiers);
        } catch (err) {
            if (err instanceof MalformedRate) {
                // Unknown, not unpriced-elsewhere: the override exists to shadow
                // the published rate, so falling through to the Price List would
                // price at the number an operator declared wrong.
                return null;
            }
            throw err;
        }

        // A row naming a model and a window but no rate cannot shadow anything, and
        // returning it would assert a priced model whose every unit is unpriced.
        if (!hasAnyRate(card) && !variants && !tiers) return null;

        const overrideCard: ModelPricing = {
            ...card,
            ...(variants ? { variants } : {}),
            ...(tiers ? { tiers } : {}),
            currency: override.currency || CURRENCY,
            source: 'operator-override',
            // The override's OWN region, not the region asked about: a wildcard
            // override is genuinely region-agnostic and must not be recorded as
            // if it were specific to whichever region happened to resolve it.
            region: override.region || ANY_REGION,
        };
        fillFromCheapestTier(overrideCard, tiers);
        return overrideCard;
    }

    // Exact id first, slug second. fal and Fireworks key rates by the id the
    // catalog stores verbatim (`fal-ai/flux/dev`,
    // `accounts/fireworks/models/…`), and slugging those would strip the very
    // characters that identify them — `pricingSlug` exists for Bedrock, which
    // publishes the same model under several spellings across two catalogs.
    //
    // The model's OWN slug is tried before any alias, so an alias can only fill a
    // gap and never shadow a rate AWS publishes under the model's real name.
    const candidates = [providerModelId, ...pricingSlugCandidates(providerModelId)];
    const fromApi = candidates.reduce<ProviderRate | undefined>(
        (found, key) => found ?? priceList[key],
        undefined,
    );
    if (fromApi) {
        const seconds =
            fromApi.perSecondUnattributed !== undefined
                ? attributeSeconds(fromApi.perSecondUnattributed, options.modalities ?? [])
                : {};
        const apiCard: ModelPricing = {
            // Attributed seconds first, so a rate the Price List named explicitly
            // (audio or video in its usagetype) always wins over one inferred from
            // the model's modalities.
            ...seconds,
            ...fromApi.rates,
            ...(fromApi.variants ? { variants: fromApi.variants } : {}),
            ...(fromApi.tiers ? { tiers: fromApi.tiers } : {}),
            currency: CURRENCY,
            source: fromApi.source ?? 'aws-price-list',
            priceListEffectiveDate: fromApi.effectiveDate,
            priceListVersion: fromApi.version,
            // The price list was fetched for exactly this region (the gateway
            // filters on regionCode), so the rate is specific to it.
            region,
        };
        // Tiered rates with no base price would otherwise resolve as unpriced for any
        // invocation that names no tier.
        fillFromCheapestTier(apiCard, fromApi.tiers);
        return apiCard;
    }

    // LAST RESORT. Reached only because the provider published no rate for this
    // model at all — a seed never displaces a live one.
    const seed = resolveOverride(options.seeds ?? [], providerModelId, region, at);
    if (seed) {
        let seeded: RateCard;
        try {
            seeded = parseRateCard(seed);
        } catch (err) {
            if (err instanceof MalformedRate) return null;
            throw err;
        }
        if (hasAnyRate(seeded)) {
            return {
                ...seeded,
                currency: seed.currency || CURRENCY,
                source: 'repository-seed',
                effectiveFrom: seed.effectiveFrom,
                // The seed's own region, so a `*` row is not recorded as though it
                // were specific to whichever region happened to resolve it.
                region: seed.region || ANY_REGION,
            };
        }
    }

    return null;
}

/**
 * Whether the newly-resolved rate differs from the stored one and should be
 * written. A null `next` (no rate resolved) never overwrites an existing rate,
 * so a transient Price List gap can't wipe pricing. Returns false when the rate
 * is unchanged — this is what prevents re-logging identical pricing every sync.
 *
 * EVERY rate field and every variant table is compared. While this read two
 * fields, a corrected `perImage`, cache rate, or batch table resolved, compared
 * equal on tokens, and was never written — so the catalog kept serving the rate an
 * operator had already replaced, and the only rates that could ever be corrected
 * were the two text ones.
 */
export function pricingChanged(
    current: ModelPricing | undefined,
    next: ModelPricing | null,
): boolean {
    if (!next) return false;
    if (!current) return true;
    if (current.currency !== next.currency) return true;
    if (RATE_FIELDS.some((field) => current[field] !== next[field])) return true;
    return tablesChanged(current.variants, next.variants) || tablesChanged(current.tiers, next.tiers);
}

/** Whether two sets of named rate tables differ in any name or any rate. */
function tablesChanged(
    current: Record<string, RateCard> | undefined,
    next: Record<string, RateCard> | undefined,
): boolean {
    const names = new Set([...Object.keys(current ?? {}), ...Object.keys(next ?? {})]);
    for (const name of names) {
        const a = current?.[name];
        const b = next?.[name];
        if (!a || !b) return true;
        if (RATE_FIELDS.some((field) => a[field] !== b[field])) return true;
    }
    return false;
}

/**
 * Whether the stored row's PROVENANCE has drifted from the newly-resolved rate
 * even though the rate itself is identical.
 *
 * Deliberately separate from {@link pricingChanged} rather than folded into it.
 * The catalog row is keyed `PROVIDER_MODEL#{provider}#{modelId}` with no region,
 * so it holds one rate per model and a multi-region sync leaves whichever region
 * ran last. `region` and `source` exist precisely so a reader can tell "this is
 * the eu-west-1 rate" from "this is the rate" — but change detection ignored
 * them, so when two regions resolved the SAME number the write was skipped and
 * the row kept claiming the previous region and source indefinitely. The field
 * that exists to prevent a misreading was itself the thing misreading.
 *
 * Kept out of `pricingChanged` because merging them would break two documented
 * invariants at once: `effectiveFrom` advances only when the RATE changes, and
 * PRICE_HISTORY records rate changes only. A region that alternates between
 * syncs would otherwise append a history entry and re-anchor `effectiveFrom` on
 * every run, for a price that never moved.
 */
export function provenanceChanged(
    current: ModelPricing | undefined,
    next: ModelPricing | null,
): boolean {
    if (!next || !current) return false;
    return (
        current.region !== next.region ||
        current.source !== next.source ||
        current.priceListEffectiveDate !== next.priceListEffectiveDate ||
        current.priceListVersion !== next.priceListVersion
    );
}
