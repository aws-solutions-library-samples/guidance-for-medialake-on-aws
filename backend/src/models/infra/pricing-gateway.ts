/**
 * AWS Price List API adapter — fetches Amazon Bedrock per-token rates.
 *
 * The Price List API has no dedicated AWS SDK client bundled here, so we call
 * its JSON-RPC endpoint directly with SigV4 signing (mirrors the signing used
 * in prompt-resolver / integration-client). The endpoint lives only in a few
 * regions; we always sign against `us-east-1` (the Price List home region) and
 * filter the results by the Bedrock region we care about.
 *
 * TWO SERVICE CODES, because Bedrock pricing is published in two places.
 *
 * `AmazonBedrock` is the original catalog. It names the model inside
 * `usagetype` (`USE1-Claude3Sonnet-input-tokens`) and covers the older
 * generation only — the newest Claude it knows about is Claude 3 Sonnet.
 *
 * `AmazonBedrockFoundationModels` is where every current model is published, as
 * an AWS Marketplace offering. There the `usagetype` is generic
 * (`USE1-MP:USE1_InputTokenCount-Units`) and the model lives in `servicename`
 * ("Claude Sonnet 4.6 (Amazon Bedrock Edition)").
 *
 * This adapter previously queried only the first, and its own docstring recorded
 * the conclusion that "the API does not expose Anthropic Claude output rates".
 * It does — under the second service code, input and output both. The effect of
 * missing it was silent and total: no modern model got a price list rate, so
 * every one of them depended on someone hand-maintaining a curated override,
 * and a model absent from that file was recorded PRICING_UNAVAILABLE.
 *
 * REGIONAL vs GLOBAL. Both catalogs publish two on-demand rates per model: a regional
 * one (`..._InputTokenCount-Units`, `..._input_tokens_standard-Units`,
 * `-input-tokens`) and a global one (`..._InputTokenCount_Global-Units`,
 * `..._input_tokens_global_standard-Units`, `-input-tokens-cross-region-global`).
 * They are not always equal — Claude Sonnet 4.5 and later are $3.30 / $16.50
 * regional against $3.00 / $15.00 global, while Claude Sonnet 4 is $3.00 / $15.00
 * either way. The regional rate is the one taken, because `toBedrockInvocationId`
 * invokes these models through a regional inference profile (`us.anthropic...`);
 * billing them at the global rate would understate every Claude 4.5+ call by 10%.
 * The same rule applies to every field (cache, batch, per-second), not only the
 * plain token pair; see {@link LAYER_ORDER}.
 *
 * CACHE TTL. A cache write is published at the default 5-minute TTL and again at
 * one hour (`CacheWrite1hInputTokenCount`, `cache_write_tokens_1h_standard`) or
 * thirty minutes, at a higher price. This service writes default-TTL cache points,
 * so the default rate is the one taken and a longer TTL fills in only when nothing
 * shorter is published.
 *
 * All failures are swallowed — pricing then falls back to curated-only and sync
 * continues.
 */

import { SignatureV4 } from '@smithy/signature-v4';
import { Sha256 } from '@aws-crypto/sha256-js';
import { defaultProvider } from '@aws-sdk/credential-provider-node';
import { HttpRequest } from '@smithy/protocol-http';
import { Logger } from '@aws-lambda-powertools/logger';
import { VENDOR_WORDS, pricingSlug, type ProviderRate, type RateField } from '../domain/pricing.js';
import {
    DEFAULT_VARIANT,
    parseRateUnit,
    parseTokenSide,
    rateFieldFor,
    toFieldScale,
} from '../domain/cost-units.js';
import type { RateCard } from '../domain/models.js';
import { addCallerProof } from './caller-proof';

const logger = new Logger({ serviceName: 'models-pricing-gateway' });

/** The Price List API is served from a small set of regions; us-east-1 is canonical. */
const PRICING_API_REGION = 'us-east-1';
const PRICING_HOST = `api.pricing.${PRICING_API_REGION}.amazonaws.com`;
const GET_PRODUCTS_TARGET = 'AWSPriceListService.GetProducts';
const MAX_PAGES = 30;

/** The original catalog: model named in `usagetype`, older generation only. */
const SERVICE_CODE_LEGACY = 'AmazonBedrock';
/** Marketplace catalog: model named in `servicename`, every current model. */
const SERVICE_CODE_FOUNDATION_MODELS = 'AmazonBedrockFoundationModels';

/** Suffix Marketplace appends to every model's `servicename`. */
const BEDROCK_EDITION_SUFFIX = /\s*\(amazon bedrock edition\)\s*$/i;

/**
 * The rates one usagetype FAMILY publishes: a scope (regional or global) at a cache
 * TTL (the 5-minute default, 30 minutes, or 1 hour).
 *
 * Both catalogs publish several prices for what the rate card holds as ONE field.
 * Every current Claude lists `InputTokenCount-Units` (regional) beside
 * `InputTokenCount_Global-Units`; the newer listings spell the same pair
 * `input_tokens_standard-Units` / `input_tokens_global_standard-Units`; the legacy
 * catalog writes `-input-tokens-cross-region-global` or `-input-tokens-global-flex`;
 * and cache writes come at `CacheWriteInputTokenCount` AND `CacheWrite1hInputTokenCount`
 * (`cache_write_tokens_1h_standard`, `cache-write-tokens-30m-standard`). Filing them
 * all into one field made the stored rate whichever product the paginated Price List
 * yielded LAST — measured across us-east-1 at the time of writing, 77 Marketplace and
 * 38 legacy (model, field) pairs could land on a wrong number that way. Claude Sonnet
 * 5.5 synced at the global input rate ($2.00 against $2.20) and the 1-hour cache
 * write rate ($4.40 against $2.75).
 *
 * So each family accumulates into its own layer, and {@link resolveRate} overlays the
 * layers in a fixed order instead of by arrival.
 */
interface RateLayer {
    /** On-demand rates, keyed by rate field. */
    rates: Record<string, number>;
    /** Variant rate tables (`batch`, `flex`, …), keyed by variant then rate field. */
    variants: Record<string, Record<string, number>>;
    /**
     * Output-tier rate tables (Nova Canvas resolution and quality), keyed by tier
     * then rate field. Absent for the great majority of models, which price one
     * output the same however it is requested.
     */
    tiers?: Record<string, Record<string, number>>;
    /**
     * A per-second rate whose usagetype did not say whether it is audio or video.
     *
     * Held apart rather than guessed: assigning a video rate to an audio model
     * prices a transcription at the wrong number with full confidence. The
     * consumer knows the model's output modalities and attributes it (see
     * `attributeSeconds` in domain/pricing.ts).
     */
    perSecondUnattributed?: number;
}

/** Where a usagetype's price is charged: a regional inference profile or the global one. */
type RateScope = 'regional' | 'global';

/**
 * How long a cache write keeps the prompt. `undefined` is the default 5 minutes, which
 * is what this service's cache points get; the longer TTLs cost more per token.
 */
type CacheTtl = '30m' | '1h';

/**
 * Resolution order of a layer, lower first.
 *
 * Regional before global: `toBedrockInvocationId` invokes through a regional
 * inference profile (`us.anthropic…`), and the regional rate is 10% higher on every
 * Claude 4.5+. Default TTL before 30m before 1h: the service writes 5-minute cache
 * points, and a longer TTL is a dearer write. A model that publishes ONLY a longer
 * TTL (Kimi K3 lists 30-minute writes and nothing shorter) still gets that one, because
 * it is then the only cache the model offers.
 */
const LAYER_ORDER = [
    'regional',
    'regional-30m',
    'regional-1h',
    'global',
    'global-30m',
    'global-1h',
] as const;
type LayerKey = (typeof LAYER_ORDER)[number];

function layerKey(scope: RateScope, ttl: CacheTtl | undefined): LayerKey {
    return ttl ? `${scope}-${ttl}` : scope;
}

/** A rate accumulated across separate products, any of which may arrive first. */
interface PartialRate {
    layers: Partial<Record<LayerKey, RateLayer>>;
    /**
     * Duration rates dropped because they belong to a billing MODE and the usagetype
     * named neither audio nor video.
     *
     * Counted rather than silently lost: the direction is safe (the model reports
     * unpriced, never a wrong number), but a rate that vanishes without a number is
     * indistinguishable from one AWS never published. Holding one unattributed
     * per-second value PER variant would be the fuller fix; it is not built because no
     * such rate exists in either catalog today, and an unused structure is its own
     * maintenance cost.
     */
    droppedVariantDurations?: number;
    /**
     * Long-context rates skipped. Claude Haiku 5.5 and GPT-6 Astra publish a second
     * price for prompts past the standard context window (`input_tokens_long_ctx_…`,
     * five times the base rate). The service does not record which window a call
     * fell into, so the rate has no field to go in; filing it where the base rate goes
     * would charge every call at the long-context price.
     */
    skippedLongContext?: number;
    effectiveDate?: string;
}

interface PriceListProduct {
    product?: { attributes?: Record<string, string> };
    terms?: { OnDemand?: Record<string, OnDemandTerm> };
}
interface OnDemandTerm {
    priceDimensions?: Record<string, PriceDimension>;
    effectiveDate?: string;
}

interface PriceDimension {
    unit?: string;
    pricePerUnit?: { USD?: string };
}

interface GetProductsResponse {
    PriceList?: string[];
    NextToken?: string;
}

/** Normalize a usagetype model segment into the same compact slug domain/pricing uses. */
function usagetypeSlug(usagetype: string, suffix: string): string {
    const base = usagetype.slice(0, -suffix.length); // drop "-input-tokens"/"-output-tokens"
    const modelPart = base.includes('-') ? base.slice(base.indexOf('-') + 1) : base; // drop region prefix
    return modelPart
        .toLowerCase()
        .replace(/-instruct/g, '')
        .replace(/[^a-z0-9]/g, '');
}

/** Convert a per-unit USD string to a per-1K-token number. */
function toPer1k(unit: string, usd: string): number {
    const value = Number(usd);
    return unit === '1M tokens' ? value / 1000 : value; // else "1K tokens"
}

// ─── Unit-driven rate classification ──────────────────────────────────
//
// The Price List states a price and the UNIT it is per. Reading that unit is what
// lets this gateway carry an image or per-second rate at all: it previously
// accepted only '1K tokens' / '1M tokens' and dropped every other dimension,
// which is why `perImage` and `perAudioSecond` could never be synced and had to be
// hand-written as overrides for every media model.
//
// Two things must be decided per product: WHICH unit the price is in (from
// `unit`), and WHICH SIDE / VARIANT it applies to (from `usagetype` — a unit of
// '1K tokens' says nothing about input vs output vs cache read).

/** What a usagetype says about how to file its price. */
interface UsagetypeTarget {
    /** Rate table this price belongs to — `batch` is a distinct rate, not a rate. */
    variant: string;
    /** True for provisioned/reserved throughput, which this service never bills. */
    excluded: boolean;
    /** Which inference-profile scope the price is for. See {@link LAYER_ORDER}. */
    scope: RateScope;
    /** Cache-write TTL the price is for, when the usagetype names one longer than default. */
    cacheTtl?: CacheTtl;
    /**
     * True for a long-context price (`input_tokens_long_ctx_standard`): a second rate for
     * prompts past the standard window, which this service has no field for. See
     * PartialRate.skippedLongContext.
     */
    longContext: boolean;
    /** True when the usagetype names video, false for audio, undefined when silent. */
    video?: boolean;
    /**
     * Output tier the price applies to, where the usagetype names one.
     *
     * Nova Canvas states resolution and quality in the usagetype
     * (`USE1-NovaCanvas-T2I-1024-Standard`) and charges a different price for each
     * combination. The task segment (`T2I` versus `I2I`) is deliberately NOT part of
     * the tier: AWS prices both identically at every resolution and quality, so
     * folding it in would double the tier count and make callers carry a distinction
     * that does not affect the bill.
     */
    tier?: string;
}

/** Resolution-and-quality tier named by an image usagetype, or undefined. */
function imageTier(usagetypeLower: string): string | undefined {
    const match = /-(\d{3,4})-(standard|premium)(?![a-z])/.exec(usagetypeLower);
    return match ? `${match[1]}-${match[2]}` : undefined;
}

/**
 * `global` as its own segment, in every spelling the two catalogs use:
 * `_Global-Units`, `_Global_Batch-Units`, `_global_standard-Units`,
 * `-cross-region-global`, `-global-flex`. Matched as a whole segment so a model whose
 * name merely contains the letters is not read as a global rate.
 */
const GLOBAL_SEGMENT = /(?:^|[-_])global(?=[-_]|$)/;

/**
 * A cache-write TTL, in the spellings the catalogs use: glued to the side in the
 * older Marketplace form (`CacheWrite1hInputTokenCount`), its own segment in the newer
 * one and in the legacy catalog (`cache_write_tokens_1h_standard`,
 * `cache-write-tokens-30m-flex`).
 */
const CACHE_TTL = /(?:cachewrite|[-_])(1h|30m)(?=[-_a-z]|$)/;

const LONG_CONTEXT = /(?:^|[-_])long[-_]?(?:ctx|context)(?=[-_]|$)/;

/**
 * Read a usagetype for the side, variant, scope and media hints it carries.
 *
 * Cache reads and writes are RECOGNIZED rather than dropped. The previous
 * classifier matched whole segments specifically so `CacheReadInputTokenCount`
 * could not be mistaken for `InputTokenCount` — correct, but it then discarded the
 * cache rate entirely because `ModelPricing` had nowhere to put it. It does now,
 * and the service writes cache points itself, so dropping the rate meant every
 * cached prompt was priced as if it had none.
 *
 * Batch is filed as a VARIANT for the same reason: it is the same tokens at half
 * the rate, so pricing a batch job from the on-demand table doubles it.
 * Provisioned throughput is excluded outright — it bills per model-unit-hour
 * whether or not anything is invoked, which is not a per-invocation cost at all.
 */
export function classifyUsagetype(usagetype: string): UsagetypeTarget {
    const u = usagetype.toLowerCase();

    const excluded =
        u.includes('provisioned') ||
        u.includes('reserved') ||
        u.includes('commitment') ||
        u.includes('model-units');

    const variant = billingVariant(u);
    const scope: RateScope = GLOBAL_SEGMENT.test(u) ? 'global' : 'regional';
    // Only a cache WRITE has a TTL; the pattern is not consulted for anything else,
    // so a `1h` elsewhere in some future usagetype cannot move a rate into a TTL layer.
    const ttlMatch = parseTokenSide(u) === 'cacheWrite' ? CACHE_TTL.exec(u) : null;
    const cacheTtl = ttlMatch ? (ttlMatch[1] as CacheTtl) : undefined;
    const longContext = LONG_CONTEXT.test(u);

    // Whether a duration rate is audio or video, where the usagetype says. `t2v` and
    // `i2v` are Nova Reel's task codes (text-to-video, image-to-video) and are the only
    // place it names the medium — `USE1-NovaReel-T2V-Medfps-HDRes` never spells out
    // "video". Without them the rate stayed unattributed and had to be inferred from
    // the model's modalities, which works but is a guess where the source was explicit.
    const video =
        u.includes('video') || /-[ti]2v(?![a-z])/.test(u)
            ? true
            : u.includes('audio') || u.includes('speech')
              ? false
              : undefined;

    const tier = imageTier(u);

    return {
        variant,
        excluded,
        scope,
        longContext,
        video,
        ...(cacheTtl ? { cacheTtl } : {}),
        ...(tier ? { tier } : {}),
    };
}

/**
 * Billing-mode qualifiers that AWS appends to a usagetype, and the variant each
 * one files under.
 *
 * EVERY mode has to be named. Only `batch` was recognized before, so `flex`,
 * `priority`, `latency-optimized` and `custom-model` were all classified as the
 * DEFAULT variant and wrote into the on-demand rate table — whichever product the
 * paginated Price List yielded last won. That is how Nova Pro came to report its
 * `priority` output rate ($0.0056) as on-demand ($0.0032), and it made the stored
 * rate depend on response ordering rather than on the data. Measured across
 * us-east-1, 27 of 41 comparable models carried a sibling variant's price.
 *
 * `standard` is the qualifier AWS uses for on-demand on the newer `-mantle-`
 * usagetypes, so it maps to the default rather than to a variant of its own.
 */
const BILLING_VARIANTS: ReadonlyArray<readonly [needle: string, variant: string]> = [
    ['batch', 'batch'],
    ['flex', 'flex'],
    ['priority', 'priority'],
    // Both spellings occur: hyphenated in the legacy catalog, concatenated in
    // Marketplace usagetypes.
    ['latency-optimized', 'latency-optimized'],
    ['latencyoptimized', 'latency-optimized'],
    ['custom-model', 'custom-model'],
];

function billingVariant(usagetypeLower: string): string {
    for (const [needle, variant] of BILLING_VARIANTS) {
        if (usagetypeLower.includes(needle)) return variant;
    }
    return DEFAULT_VARIANT;
}

/**
 * File one price into an accumulator's rates or variant table.
 *
 * Unit interpretation, token sides and the field/scale mapping all come from
 * `domain/cost-units.ts`. This file used to carry its own copies, and they had already
 * drifted: the local version knew nothing about `computeSeconds`, so a `GPU-Hours`
 * price fell into the duration branch, became an unattributed per-second rate, and was
 * then attributed from the model's modalities — pricing a transcription at a GPU rate.
 * Two implementations of one vocabulary diverge silently, and the divergence shows up
 * as a wrong charge rather than an error.
 *
 * What stays here is only what is specific to the AWS Price List: which usagetypes are
 * EXCLUDED (provisioned and reserved throughput bill whether or not anything is
 * invoked), which billing MODE a usagetype belongs to (`batch`), which LAYER (scope
 * and cache TTL) it prices, and the audio/video hint that only this source states in
 * its usagetype.
 *
 * @returns the rate field written, or null when the price could not be attributed.
 */
function fileRate(
    entry: PartialRate,
    usagetype: string,
    unit: string,
    usd: string,
): { field: RateField | 'perSecondUnattributed'; variant: string; value: number } | null {
    const parsed = parseRateUnit(unit);
    if (!parsed) return null;

    const classified = classifyUsagetype(usagetype);
    if (classified.excluded) return null;
    if (classified.longContext) {
        entry.skippedLongContext = (entry.skippedLongContext ?? 0) + 1;
        return null;
    }

    const value = Number(usd);
    if (!Number.isFinite(value) || value < 0) return null;

    // The side comes from the usagetype, which is where this source states it. A token
    // price with no side is refused by `rateFieldFor`, because charging an output rate
    // as input is a wrong number rather than a partial one.
    const resolved = rateFieldFor(parsed, parseTokenSide(usagetype));
    if (!resolved) return null;

    // The media hint applies ONLY to an otherwise unattributed duration. A rate the
    // shared parser already identified as compute time must not be turned into audio or
    // video by a word elsewhere in the usagetype.
    const field: RateField | 'perSecondUnattributed' =
        resolved.field === 'perSecondUnattributed' && classified.video !== undefined
            ? classified.video
                ? 'perVideoSecond'
                : 'perAudioSecond'
            : resolved.field;

    const rate = toFieldScale(value, parsed, resolved.scale);
    const layer = (entry.layers[layerKey(classified.scope, classified.cacheTtl)] ??= {
        rates: {},
        variants: {},
    });

    if (field === 'perSecondUnattributed') {
        if (classified.variant === DEFAULT_VARIANT) {
            layer.perSecondUnattributed = rate;
        } else {
            // A duration rate under a billing mode has nowhere to go: the rate shape
            // holds one unattributed per-second value, for on-demand. Counted so the
            // loss is visible rather than silent.
            entry.droppedVariantDurations = (entry.droppedVariantDurations ?? 0) + 1;
        }
        return { field, variant: classified.variant, value: rate };
    }

    // A tiered price goes to its tier table. It also seeds the BASE card when it is
    // the base tier, so a caller that names no tier gets the documented entry price
    // rather than whichever tier the paginated Price List happened to yield last.
    if (classified.tier) {
        (layer.tiers ??= {})[classified.tier] ??= {};
        layer.tiers[classified.tier][field] = rate;
        if (classified.tier === BASE_IMAGE_TIER) layer.rates[field] = rate;
        return { field, variant: classified.variant, value: rate };
    }

    const table =
        classified.variant === DEFAULT_VARIANT
            ? layer.rates
            : (layer.variants[classified.variant] ??= {});
    table[field] = rate;
    return { field, variant: classified.variant, value: rate };
}

/**
 * Tier whose price also becomes the model's base rate.
 *
 * The lowest resolution at standard quality is the price AWS documents as the
 * model's entry rate, and it is the cheapest of the four — so a caller that fails
 * to name a tier under-reports rather than over-charges, and the discrepancy shows
 * up as a total below the bill instead of a refund request.
 */
const BASE_IMAGE_TIER = '1024-standard';

async function getProductsPage(
    serviceCode: string,
    region: string,
    nextToken: string | undefined,
    signer: SignatureV4,
): Promise<GetProductsResponse> {
    const body = JSON.stringify({
        ServiceCode: serviceCode,
        Filters: [{ Type: 'TERM_MATCH', Field: 'regionCode', Value: region }],
        MaxResults: 100,
        ...(nextToken ? { NextToken: nextToken } : {}),
    });

    const request = new HttpRequest({
        method: 'POST',
        protocol: 'https:',
        hostname: PRICING_HOST,
        path: '/',
        headers: {
            host: PRICING_HOST,
            'Content-Type': 'application/x-amz-json-1.1',
            'X-Amz-Target': GET_PRODUCTS_TARGET,
        },
        body,
    });

    // Inside the signature: the authorizer binds models-api to its role.

    await addCallerProof(request);

    const signed = await signer.sign(request);
    const response = await fetch(`https://${PRICING_HOST}/`, {
        method: 'POST',
        headers: signed.headers as Record<string, string>,
        body,
    });

    if (!response.ok) {
        throw new Error(`Price List API ${response.status} ${response.statusText}`);
    }
    return (await response.json()) as GetProductsResponse;
}

/**
 * Slug for a Marketplace product, derived from `servicename`.
 *
 * "Claude Sonnet 4.6 (Amazon Bedrock Edition)" -> "claudesonnet46", which is
 * exactly what `pricingSlug("anthropic.claude-sonnet-4-6")` produces — so
 * Marketplace rates land in the same keyspace the legacy source and the
 * consumer already use, and nothing downstream needs to know there are two
 * sources.
 *
 * A leading VENDOR word is dropped for the same reason `pricingSlug` drops the
 * vendor prefix from a model id: Marketplace names the vendor for some products
 * ("Anthropic Claude Sonnet 4.6") and not others, so keeping it produced
 * `anthropicclaudesonnet46` for those — a key no consumer ever looks up, which
 * silently discards the rate rather than failing. Split on whitespace rather than
 * on dots, because a version like "3.5" carries a legitimate dot.
 */
function servicenameSlug(servicename: string): string {
    const words = servicename.replace(BEDROCK_EDITION_SUFFIX, '').trim().split(/\s+/);
    if (words.length > 1 && VENDOR_WORDS.has(words[0].toLowerCase())) {
        words.shift();
    }
    // Normalized through the same function as model ids and legacy usagetypes, so
    // a Marketplace listing whose name carries a version ("Stable Diffusion 3.5
    // Large v1.0") lands on the slug the model side computes rather than beside it.
    return pricingSlug(words.join('-'));
}

/** Parse one Marketplace product (model named in `servicename`) into the accumulator. */
function parseMarketplaceProduct(raw: string, acc: Record<string, PartialRate>): void {
    let product: PriceListProduct;
    try {
        product = JSON.parse(raw) as PriceListProduct;
    } catch {
        return;
    }

    const attributes = product.product?.attributes;
    const servicename = attributes?.servicename;
    const usagetype = attributes?.usagetype;
    if (!servicename || !usagetype) return;

    const slug = servicenameSlug(servicename);
    if (!slug) return;

    // Every dimension goes through the one classifier. A separate whole-segment match
    // for the plain token pair used to live here (`InputTokenCount-Units` and three
    // spellings beside it); when Marketplace renamed the dimension for Claude Sonnet 5
    // (`input_tokens_standard-Units`, `input_tokens_global_standard-Units`) nothing
    // matched, both prices fell through to the generic path, and the stored input rate
    // became whichever of the two arrived last. The classifier reads the side and the
    // scope from the words rather than from an exact list, so a renamed dimension still
    // lands in the right layer.
    fileProduct(product, usagetype, (acc[slug] ??= { layers: {} }));
}

/** File every on-demand dimension of a product into one slug's accumulator. */
function fileProduct(product: PriceListProduct, usagetype: string, entry: PartialRate): void {
    for (const term of Object.values(product.terms?.OnDemand ?? {})) {
        for (const dim of Object.values(term.priceDimensions ?? {})) {
            const unit = dim.unit;
            const usd = dim.pricePerUnit?.USD;
            if (!unit || usd === undefined) continue;
            fileRate(entry, usagetype, unit, usd);
            if (term.effectiveDate) entry.effectiveDate = term.effectiveDate;
        }
    }
}

/**
 * Rate fields that price a model's INPUT in something other than tokens.
 *
 * Their presence is what makes an output-only token price complete rather than half a
 * pair: TwelveLabs Pegasus bills seconds of input video plus output tokens, so it has
 * no input token rate to be missing.
 */
const NON_TOKEN_INPUT_FIELDS = [
    'perVideoSecond',
    'perAudioSecond',
    'perImage',
    'perMegapixel',
    'per1kCharacters',
    'perSecondUnattributed',
] as const;

/** Overlay rate tables: a later table fills only the fields an earlier one left empty. */
function fillGaps(
    into: Record<string, number>,
    from: Record<string, number> | undefined,
): Record<string, number> {
    for (const [field, value] of Object.entries(from ?? {})) {
        if (into[field] === undefined) into[field] = value;
    }
    return into;
}

/**
 * The on-demand token pair of one table, taken from ONE scope.
 *
 * Picking per side would allow a regional input beside a global output — a price that
 * does not exist. Regional wins when it published either side; otherwise global. A
 * side the chosen scope did not publish stays empty even if the other scope has it,
 * and the whole/half rules below decide what that means.
 */
function tokenPair(
    layers: PartialRate['layers'],
    pick: (layer: RateLayer) => Record<string, number> | undefined,
): { input?: number; output?: number; outputExistsSomewhere: boolean } {
    const sides = (scope: RateScope) => {
        // Cache-TTL layers never carry the plain pair; only the scope's base layer can.
        const table = pick(layers[scope] ?? { rates: {}, variants: {} });
        return { input: table?.inputPer1kTokens, output: table?.outputPer1kTokens };
    };
    const regional = sides('regional');
    const global = sides('global');
    const regionalPublished = regional.input !== undefined || regional.output !== undefined;
    const chosen = regionalPublished ? regional : global;
    return {
        ...chosen,
        outputExistsSomewhere: regional.output !== undefined || global.output !== undefined,
    };
}

/**
 * Collapse one slug's layers into a rate, in {@link LAYER_ORDER}.
 *
 * Every field, in the base card and in each variant and tier table, is taken from the
 * first layer that published it. The plain token pair is the exception: both sides come
 * from one scope (see {@link tokenPair}), and then
 *
 * - an input with no output ANYWHERE is a WHOLE rate (an embedding or rerank model
 *   produces no completion for AWS to charge for; requiring the pair kept every
 *   Marketplace-listed embedding model unpriced),
 * - an input whose output is published only in the other scope is half a pair and
 *   yields no token rate (pricing it would report prompts as the whole cost),
 * - an output with no input is whole only when the model bills its input in another
 *   unit (TwelveLabs Pegasus: seconds of input video plus output tokens). A text model
 *   that bills completions certainly bills prompts, so otherwise it is refused.
 */
function resolveRate(entry: PartialRate): ProviderRate | null {
    const ordered = LAYER_ORDER.map((key) => entry.layers[key]).filter(
        (layer): layer is RateLayer => layer !== undefined,
    );
    if (ordered.length === 0) return null;

    const rates: Record<string, number> = {};
    const variants: Record<string, Record<string, number>> = {};
    const tiers: Record<string, Record<string, number>> = {};
    let perSecondUnattributed: number | undefined;
    for (const layer of ordered) {
        fillGaps(rates, layer.rates);
        for (const [name, table] of Object.entries(layer.variants)) {
            fillGaps((variants[name] ??= {}), table);
        }
        for (const [name, table] of Object.entries(layer.tiers ?? {})) {
            fillGaps((tiers[name] ??= {}), table);
        }
        perSecondUnattributed ??= layer.perSecondUnattributed;
    }

    const nonTokenInput =
        NON_TOKEN_INPUT_FIELDS.some((field) => rates[field] !== undefined) ||
        perSecondUnattributed !== undefined;
    const applyPair = (
        table: Record<string, number>,
        pair: ReturnType<typeof tokenPair>,
        wholeOrHalf: boolean,
    ): void => {
        delete table.inputPer1kTokens;
        delete table.outputPer1kTokens;
        const { input, output, outputExistsSomewhere } = pair;
        if (!wholeOrHalf) {
            // A variant table keeps whatever its scope published. Batch is listed
            // one side at a time for some models, and a lone batch output is still
            // the batch output rate.
            if (input !== undefined) table.inputPer1kTokens = input;
            if (output !== undefined) table.outputPer1kTokens = output;
            return;
        }
        if (input !== undefined && output !== undefined) {
            table.inputPer1kTokens = input;
            table.outputPer1kTokens = output;
        } else if (input !== undefined && !outputExistsSomewhere) {
            table.inputPer1kTokens = input;
        } else if (output !== undefined && input === undefined && nonTokenInput) {
            table.outputPer1kTokens = output;
        }
    };
    applyPair(rates, tokenPair(entry.layers, (layer) => layer.rates), true);
    for (const name of Object.keys(variants)) {
        applyPair(
            variants[name],
            tokenPair(entry.layers, (layer) => layer.variants[name]),
            false,
        );
        if (Object.keys(variants[name]).length === 0) delete variants[name];
    }

    // A slug with no usable rate at all is skipped. A slug with, say, only an image
    // rate is NOT skipped: requiring a token pair is what kept every media model
    // unpriced by this source. Nor is one whose only rates are in a variant table — a
    // batch-only rate is still a rate.
    const hasAny =
        Object.keys(rates).length > 0 ||
        Object.keys(variants).length > 0 ||
        Object.keys(tiers).length > 0 ||
        perSecondUnattributed !== undefined;
    if (!hasAny) return null;

    return {
        rates: rates as RateCard,
        ...(Object.keys(variants).length > 0
            ? { variants: variants as Record<string, RateCard> }
            : {}),
        ...(Object.keys(tiers).length > 0 ? { tiers: tiers as Record<string, RateCard> } : {}),
        ...(perSecondUnattributed !== undefined ? { perSecondUnattributed } : {}),
        effectiveDate: entry.effectiveDate,
    };
}

/** Page through one service code, handing each raw product to `onProduct`. */
async function collectProducts(
    serviceCode: string,
    bedrockRegion: string,
    signer: SignatureV4,
    onProduct: (raw: string) => void,
): Promise<void> {
    let nextToken: string | undefined;
    let pages = 0;
    do {
        const page = await getProductsPage(serviceCode, bedrockRegion, nextToken, signer);
        for (const raw of page.PriceList ?? []) {
            onProduct(raw);
        }
        nextToken = page.NextToken;
        pages += 1;
    } while (nextToken && pages < MAX_PAGES);
}

/**
 * Parse a legacy product (model named in `usagetype`) into the accumulator.
 *
 * The model segment is recovered by stripping the KNOWN suffix that named the
 * dimension (`-input-tokens`, `-image-1024x1024`, …). Since the suffix vocabulary
 * is open-ended, the slug is taken from the usagetype up to the first
 * dimension-ish word instead of matching an exact list — a new suffix then still
 * lands under the right model rather than creating a slug nothing looks up.
 */
function parseProduct(raw: string, acc: Record<string, PartialRate>): void {
    let product: PriceListProduct;
    try {
        product = JSON.parse(raw) as PriceListProduct;
    } catch {
        return;
    }

    const usagetype = product.product?.attributes?.usagetype;
    if (!usagetype) return;

    const slug = legacySlug(usagetype);
    if (!slug) return;

    fileProduct(product, usagetype, (acc[slug] ??= { layers: {} }));
}

/**
 * Words that begin the dimension part of a legacy usagetype.
 *
 * Array ORDER is irrelevant: the loop below keeps the lowest index across all markers,
 * so `-input-tokens` wins over `-tokens` by POSITION, not by being listed first. (An
 * earlier comment claimed order mattered, which would have invited a reorder on the
 * belief that behaviour changed with it.)
 */
const LEGACY_DIMENSION_MARKERS = [
    'cache-read',
    'cache-write',
    'input-tokens',
    'output-tokens',
    'tokens',
    'image',
    'megapixel',
    // Nova Canvas states its dimension as the TASK — `T2I` (text-to-image) and
    // `I2I` (image-to-image) — followed by resolution and quality, as in
    // `USE1-NovaCanvas-T2I-1024-Standard`. Without these markers no marker matched,
    // `legacySlug` returned null, and the product was discarded before pricing:
    // all eight published Nova Canvas per-image rates were thrown away and every
    // Bedrock image generation reported as unpriced.
    't2i',
    'i2i',
    // Nova Reel names the task the same way for video: `USE1-NovaReel-T2V-Medfps-HDRes`
    // (text-to-video) and `-I2V-` (image-to-video). Without these no marker matched and
    // the model's published per-second price was discarded.
    't2v',
    'i2v',
    'step',
    'second',
    'minute',
    'character',
    'quer',
    'request',
] as const;

/**
 * Token MODALITY segments that name what the tokens carry, not which model.
 *
 * Nova Sonic prices speech and text tokens separately and states the modality in the
 * usagetype: `USE1-NovaSonic-speech-input-tokens` and `USE1-NovaSonic-text-input-tokens`.
 * The dimension cut lands after the modality, leaving `novasonic-speech` and
 * `novasonic-text` — two slugs for one model, neither matching the model id, which is
 * why Nova Sonic resolved to no rate at all. Removing the segment collapses both onto
 * `novasonic`; `parseTokenSide` keeps them apart by FIELD instead.
 */
const TOKEN_MODALITY_SEGMENTS = ['-speech', '-text'] as const;

/**
 * Model slugs whose usagetypes carry a token modality, once the segment is removed.
 *
 * An explicit list because the two cases are structurally IDENTICAL and only differ in
 * meaning. `TitanEmbeddingV2-Text-input-tokens` puts the modality in the same position
 * Nova Sonic does, but there "Text" names the MODEL — Titan Embeddings V2 Text as
 * against Titan Embeddings G1 Image — and stripping it produced a slug matching
 * nothing, silently unpricing a model that had worked. A general rule cannot tell them
 * apart, so the narrow list is the honest form: a family qualifies only once someone
 * has checked that the same model is published under more than one token modality.
 */
const TOKEN_MODALITY_MODELS: ReadonlySet<string> = new Set(['novasonic', 'novasonic2']);

/** Model slug from a legacy usagetype, or null when it names no model. */
export function legacySlug(usagetype: string): string | null {
    // The region prefix is stripped from the ORIGINAL casing, before lowercasing,
    // because uppercase is what distinguishes it: `USE1-`, `EUC1-`, `APN1-` are region
    // codes, while `Nova-` and `Claude3-` are model-name segments. The previous version
    // lowercased first and then cut at the first hyphen unconditionally, so a usagetype
    // with no region prefix and a hyphenated model name lost its first segment —
    // `Claude3-Sonnet-input-tokens` slugged to `sonnet`, landing under a key nothing
    // looks up, which reads as "no rate published" for a model that has one.
    const withoutRegion = usagetype.replace(/^[A-Z]{2,4}[0-9]?-/, '');
    const lower = withoutRegion.toLowerCase();

    let cut = lower.length;
    for (const marker of LEGACY_DIMENSION_MARKERS) {
        const at = lower.indexOf(`-${marker}`);
        if (at >= 0 && at < cut) cut = at;
    }
    if (cut === lower.length) return null; // no dimension marker ⇒ not a model rate

    let fragment = lower.slice(0, cut).replace(/-instruct/g, '').replace(/-mantle/g, '');
    // Token modality is a rate FIELD, not part of the model name — but only for the
    // families where that is true. The strip is accepted only if what remains is a
    // model known to publish more than one token modality, so a name that genuinely
    // ends in "-text" keeps it. See TOKEN_MODALITY_MODELS.
    for (const segment of TOKEN_MODALITY_SEGMENTS) {
        if (!fragment.endsWith(segment)) continue;
        const withoutModality = pricingSlug(fragment.slice(0, -segment.length));
        if (TOKEN_MODALITY_MODELS.has(withoutModality)) return withoutModality;
        break;
    }

    // Normalized through the SAME function the model side uses. Newer usagetypes
    // carry the vendor as a dot namespace (`zai.glm-4.7-input-tokens`,
    // `deepseek.v3.2-output-tokens`) exactly as model ids do, and a slug that keeps
    // a prefix the model side strips lands in a keyspace nothing reads.
    //
    // `-mantle` names the ENDPOINT rather than the model, and `-instruct` appears
    // mid-name in usagetypes where the model id omits it. Both are removed because
    // neither changes what is being priced: measured across all 22 models that
    // publish both forms in us-east-1, the `-mantle-…-standard` price equals the
    // plain on-demand price exactly. Some models publish ONLY the mantle form, so
    // dropping the segment is the difference between a rate and no rate for them.
    return pricingSlug(fragment) || null;
}

/**
 * Fetch standard on-demand Bedrock token rates for a region, keyed by the
 * compact model slug (see domain/pricing.pricingSlug).
 *
 * Both catalogs are consulted (see the module docstring), and every on-demand
 * dimension of both goes through one classifier and one resolver: the usagetype's
 * words decide the side, the billing variant, the scope (regional or global) and
 * the cache TTL, and {@link resolveRate} overlays those layers in a fixed order.
 *
 * Marketplace fills GAPS ONLY — it never overrides a rate the legacy catalog
 * produced. The two agree where they overlap on older models, and gap-filling
 * keeps the blast radius of adding this source to exactly the models that had no
 * rate at all, rather than silently repricing the ~60 that already worked.
 *
 * A half token pair yields no token rate (see resolveRate for the whole/half rules).
 * A failure in either source is swallowed independently, so one catalog being
 * unavailable still yields the other's rates rather than none.
 */
export async function fetchBedrockPriceList(
    bedrockRegion: string,
): Promise<Record<string, ProviderRate>> {
    const signer = new SignatureV4({
        service: 'pricing',
        region: PRICING_API_REGION,
        credentials: defaultProvider(),
        sha256: Sha256,
    });

    const legacyAcc: Record<string, PartialRate> = {};
    const marketplaceAcc: Record<string, PartialRate> = {};

    const sources: Array<{ label: string; run: () => Promise<void> }> = [
        {
            label: SERVICE_CODE_LEGACY,
            run: () =>
                collectProducts(SERVICE_CODE_LEGACY, bedrockRegion, signer, (raw) =>
                    parseProduct(raw, legacyAcc),
                ),
        },
        {
            label: SERVICE_CODE_FOUNDATION_MODELS,
            run: () =>
                collectProducts(SERVICE_CODE_FOUNDATION_MODELS, bedrockRegion, signer, (raw) =>
                    parseMarketplaceProduct(raw, marketplaceAcc),
                ),
        },
    ];

    for (const source of sources) {
        try {
            await source.run();
        } catch (error) {
            // Warn per source rather than abandoning both: losing Marketplace
            // costs every modern model its rate, and losing the legacy catalog
            // costs the older ones theirs. Neither should take out the other.
            logger.warn('Price List fetch failed for one service code', {
                serviceCode: source.label,
                region: bedrockRegion,
                error: error instanceof Error ? error.message : String(error),
            });
        }
    }

    // Both catalogs resolve through the same rule set (see resolveRate). The legacy
    // catalog used to have its own, narrower pass that never separated a global rate
    // from a regional one: Nova 2 Lite publishes `-input-tokens` beside
    // `-input-tokens-cross-region-global`, and the stored rate was whichever came last.
    const complete: Record<string, ProviderRate> = {};
    for (const [slug, entry] of Object.entries(legacyAcc)) {
        const rate = resolveRate(entry);
        if (rate) complete[slug] = rate;
    }

    let marketplaceResolved = 0;
    let filled = 0;
    for (const [slug, entry] of Object.entries(marketplaceAcc)) {
        const rate = resolveRate(entry);
        if (!rate) continue;
        marketplaceResolved += 1;
        if (complete[slug] === undefined) {
            complete[slug] = rate;
            filled += 1;
        }
    }

    const sum = (pick: (entry: PartialRate) => number | undefined): number =>
        [...Object.values(legacyAcc), ...Object.values(marketplaceAcc)].reduce(
            (total, entry) => total + (pick(entry) ?? 0),
            0,
        );

    logger.info('Fetched Bedrock price list', {
        region: bedrockRegion,
        legacySlugsSeen: Object.keys(legacyAcc).length,
        marketplaceSlugsSeen: Object.keys(marketplaceAcc).length,
        marketplaceRatesResolved: marketplaceResolved,
        marketplaceGapsFilled: filled,
        slugsWithAnyRate: Object.keys(complete).length,
        // Duration rates under a billing mode, which the rate shape cannot hold. Zero
        // in both catalogs today; a non-zero value means one appeared and is worth a
        // per-variant duration field.
        variantDurationRatesDropped: sum((entry) => entry.droppedVariantDurations),
        // Long-context prices, which have no field. Non-zero today (Claude Haiku 5.5,
        // GPT-6 Astra); becomes a field the day the service records the context window
        // a call fell into.
        longContextRatesSkipped: sum((entry) => entry.skippedLongContext),
    });
    return complete;
}
