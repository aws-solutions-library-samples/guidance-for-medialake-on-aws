/**
 * Regression tests for Bedrock rate ingestion.
 *
 * Every usagetype string below is REAL — captured from the live AWS Price List in
 * us-east-1 (`aws pricing get-products --service-code AmazonBedrock`) — because each
 * of these defects came from a spelling the parser did not expect, and a fixture
 * invented to match the parser would reproduce the bug rather than catch it.
 *
 * Measured before these fixes: 27 of 41 comparable models carried a WRONG rate and
 * 60 of 121 had none at all.
 */

import { describe, it, expect } from 'vitest';
import { classifyUsagetype, legacySlug } from '../../infra/pricing-gateway.js';
import { pricingSlug, pricingSlugCandidates, PRICING_SLUG_ALIASES } from '../../domain/pricing.js';
import { parseTokenSide, parseRateUnit } from '../../domain/cost-units.js';
import { calculateCost } from '../../domain/cost-calculator.js';

describe('pricingSlug: version dots', () => {
    // Slicing at the LAST dot reduced these to a single digit, which is both a miss
    // and a collision risk: `deepseek.v3.2` and `minimax.minimax-m2.1` became "2"
    // and "1", so one model could have been priced at another's rate.
    it.each([
        ['deepseek.v3.2', 'v32'],
        ['zai.glm-4.7', 'glm47'],
        ['zai.glm-5', 'glm5'],
        ['minimax.minimax-m2.1', 'minimaxm21'],
        ['minimax.minimax-m2.5', 'minimaxm25'],
        ['moonshotai.kimi-k2.5', 'kimik25'],
        ['openai.gpt-5.6-luna', 'gpt56luna'],
    ])('keeps the version in %s', (id, expected) => {
        expect(pricingSlug(id)).toBe(expected);
    });

    it('still strips a cross-region routing prefix', () => {
        // The reason the last-dot slice existed. It has to keep working.
        expect(pricingSlug('us.anthropic.claude-3-haiku-20240307-v1:0')).toBe('claude3haiku');
        expect(pricingSlug('eu.anthropic.claude-3-haiku-20240307-v1:0')).toBe('claude3haiku');
        expect(pricingSlug('in.anthropic.claude-3-haiku-20240307-v1:0')).toBe('claude3haiku');
        expect(pricingSlug('anthropic.claude-3-haiku-20240307-v1:0')).toBe('claude3haiku');
    });

    it('does not strip a vendor name that repeats inside the model name', () => {
        // `mistral.mistral-7b-instruct` is priced under `mistral7b`; stripping the
        // repeated word would leave `7b`.
        expect(pricingSlug('mistral.mistral-7b-instruct-v0:2')).toBe('mistral7b');
    });

    it('reconciles the ".0" the Price List writes and the id does not', () => {
        // Price list: `nova2.0lite-input-tokens`. Model id: `amazon.nova-2-lite-v1:0`.
        expect(pricingSlug('amazon.nova-2-lite-v1:0')).toBe('nova2lite');
        expect(legacySlug('USE1-nova2.0lite-input-tokens')).toBe('nova2lite');
    });

    it('keeps a model id and its published usagetype on the same slug', () => {
        expect(legacySlug('USE1-zai.glm-4.7-input-tokens')).toBe(pricingSlug('zai.glm-4.7'));
        expect(legacySlug('USE1-deepseek.v3.2-output-tokens')).toBe(pricingSlug('deepseek.v3.2'));
        expect(legacySlug('USE1-NovaLite-input-tokens')).toBe(pricingSlug('amazon.nova-lite-v1:0'));
    });

    it('treats the mantle endpoint as the same model', () => {
        // `-mantle` names the endpoint, not the model, and its `standard` price equals
        // the plain on-demand price for all 22 models publishing both. Some models
        // publish only the mantle form, so the segment has to go or they get no rate.
        expect(legacySlug('USE1-zai.glm-4.7-mantle-input-tokens-standard')).toBe(
            legacySlug('USE1-zai.glm-4.7-input-tokens'),
        );
        expect(legacySlug('USE1-qwen.qwen3-next-80b-a3b-instruct-mantle-input-tokens-standard')).toBe(
            pricingSlug('qwen.qwen3-next-80b-a3b'),
        );
        expect(legacySlug('USE1-nvidia.nemotron-nano-12b-v2-mantle-output-tokens-standard')).toBe(
            pricingSlug('nvidia.nemotron-nano-12b-v2'),
        );
    });

    it('still files a mantle batch price as a batch variant', () => {
        // Stripping the endpoint must not also swallow the billing mode.
        expect(classifyUsagetype('zai.glm-4.7-mantle-output-tokens-batch').variant).toBe('batch');
    });
});

describe('parseTokenSide: hyphenated cache spellings', () => {
    // These fell through to the `input` branch, so a $0 cache-write price became the
    // model's input rate and zeroed all prompt cost.
    it('reads the hyphenated Price List spelling as a cache side', () => {
        expect(parseTokenSide('USE1-NovaPro-cache-write-input-token-count')).toBe('cacheWrite');
        expect(parseTokenSide('USE1-NovaPro-cache-read-input-token-count')).toBe('cacheRead');
        expect(parseTokenSide('xai.grok-4.3-mantle-cache-read-tokens-batch')).toBe('cacheRead');
    });

    it('still reads the concatenated and underscore spellings', () => {
        expect(parseTokenSide('USE1-CacheReadInputTokenCount-Units')).toBe('cacheRead');
        expect(parseTokenSide('USE1_cache_write_tokens_standard-Units')).toBe('cacheWrite');
    });

    it('leaves a plain input or output usagetype alone', () => {
        expect(parseTokenSide('USE1-NovaPro-input-tokens')).toBe('input');
        expect(parseTokenSide('USE1-NovaPro-output-tokens')).toBe('output');
    });
});

describe('classifyUsagetype: billing modes', () => {
    // Only `batch` was recognized, so every other mode overwrote the on-demand rate
    // and the winner depended on Price List pagination order.
    it.each([
        ['USE1-NovaPro-output-tokens', 'on-demand'],
        ['USE1-NovaPro-output-tokens-batch', 'batch'],
        ['USE1-NovaPro-output-tokens-flex', 'flex'],
        ['USE1-NovaPro-output-tokens-priority', 'priority'],
        ['USE1-NovaPro-output-tokens-latency-optimized', 'latency-optimized'],
        ['USE1-NovaPro-output-tokens-custom-model', 'custom-model'],
        ['USE1-OutputTokenCount_latencyoptimized-Units', 'latency-optimized'],
    ])('files %s under %s', (usagetype, variant) => {
        expect(classifyUsagetype(usagetype).variant).toBe(variant);
    });

    it('treats the explicit "standard" qualifier as on-demand', () => {
        // How AWS spells on-demand on the newer `-mantle-` usagetypes.
        expect(classifyUsagetype('zai.glm-4.7-mantle-output-tokens-standard').variant).toBe(
            'on-demand',
        );
    });

    it('still excludes provisioned throughput', () => {
        expect(
            classifyUsagetype('USE1-NovaPro-ProvisionedThroughput-1month-ModelUnits').excluded,
        ).toBe(true);
    });
});

describe('classifyUsagetype: scope', () => {
    // Every spelling of "global" the two catalogs use. Each of these was filed into
    // the same field as its regional twin, so the stored rate was whichever arrived
    // last — 10% low on every Claude 4.5+ when global won.
    it.each([
        'USE1-MP:USE1_InputTokenCount_Global-Units',
        'USE1-MP:USE1_InputTokenCount_Global_Batch-Units',
        'USE1-MP:USE1_CacheWrite1hInputTokenCount_Global-Units',
        'USE1-MP:USE1_input_tokens_global_standard-Units',
        'USE1-MP:USE1_cache_read_tokens_global_standard-Units',
        'USE1-MP:USE1_inputVideoSecond_Global-Units',
        'USE1-Nova2.0Lite-input-tokens-cross-region-global',
        'USE1-Nova2.0Lite-input-tokens-cross-region-global-batch',
        'USE1-xai.grok-4.7-mantle-input-tokens-global-standard',
        'USE1-moonshotai.kimi-k3-mantle-cache-write-tokens-30m-global-flex',
    ])('reads %s as the global scope', (usagetype) => {
        expect(classifyUsagetype(usagetype).scope).toBe('global');
    });

    it.each([
        'USE1-MP:USE1_InputTokenCount-Units',
        'USE1-MP:USE1_input_tokens_standard-Units',
        'USE1-MP:USE1_cache_write_tokens_1h_standard-Units',
        'USE1-Nova2.0Lite-input-tokens',
        'USE1-xai.grok-4.7-mantle-input-tokens-standard',
    ])('reads %s as the regional scope', (usagetype) => {
        expect(classifyUsagetype(usagetype).scope).toBe('regional');
    });

    it('does not read a model name that merely contains the letters as global', () => {
        expect(classifyUsagetype('USE1-Globalstar-7-input-tokens').scope).toBe('regional');
    });

    it('keeps the global scope out of the billing variant', () => {
        // Global is WHERE the price applies, not a billing mode; it must not create a
        // `global` variant table nothing ever looks up.
        expect(classifyUsagetype('USE1-MP:USE1_input_tokens_global_standard-Units').variant).toBe(
            'on-demand',
        );
        expect(classifyUsagetype('USE1-MP:USE1_InputTokenCount_Global_Batch-Units').variant).toBe(
            'batch',
        );
    });
});

describe('classifyUsagetype: cache-write TTL', () => {
    // A longer TTL is a dearer write ($4.40 against $2.75 per 1M on Claude Sonnet 5.5).
    // The service writes default-TTL cache points, so the 1h price must not stand in
    // for the default one.
    it.each([
        ['USE1-MP:USE1_CacheWrite1hInputTokenCount-Units', '1h'],
        ['USE1-MP:USE1_CacheWrite1hInputTokenCount_Global-Units', '1h'],
        ['USE1-MP:USE1_cache_write_tokens_1h_standard-Units', '1h'],
        ['USE1-MP:USE1_cache_write_tokens_30m_standard-Units', '30m'],
        ['USE1-moonshotai.kimi-k3-mantle-cache-write-tokens-30m-standard', '30m'],
    ])('reads %s as a %s cache write', (usagetype, ttl) => {
        expect(classifyUsagetype(usagetype).cacheTtl).toBe(ttl);
    });

    it.each([
        'USE1-MP:USE1_CacheWriteInputTokenCount-Units',
        'USE1-MP:USE1_cache_write_tokens_standard-Units',
        'USE1-Nova2.0Lite-cache-write-input-token-count',
        // A cache READ has no TTL price, whatever else the usagetype says.
        'USE1-MP:USE1_cache_read_tokens_standard-Units',
    ])('reads %s as the default TTL', (usagetype) => {
        expect(classifyUsagetype(usagetype).cacheTtl).toBeUndefined();
    });
});

describe('classifyUsagetype: long context', () => {
    // A second price for prompts past the standard window, five times the base rate
    // on Claude Haiku 5.5. Nothing records which window a call fell into, so it has no
    // field; filing it where the base rate goes would charge every call at it.
    it.each([
        'USE1-MP:USE1_input_tokens_long_ctx_standard-Units',
        'USE1-MP:USE1_output_tokens_long_ctx_global_standard-Units',
        'USE1-MP:USE1_cache_write_tokens_1h_long_ctx_standard-Units',
    ])('flags %s as long context', (usagetype) => {
        expect(classifyUsagetype(usagetype).longContext).toBe(true);
    });

    it('leaves the standard-window price alone', () => {
        expect(classifyUsagetype('USE1-MP:USE1_input_tokens_standard-Units').longContext).toBe(
            false,
        );
    });
});

describe('legacySlug: Nova Canvas image dimensions', () => {
    // Nova Canvas states its dimension as the TASK plus resolution and quality, which
    // matched no marker, so all eight published per-image rates were discarded.
    it.each([
        'USE1-NovaCanvas-T2I-1024-Standard',
        'USE1-NovaCanvas-T2I-2048-Premium',
        'USE1-NovaCanvas-I2I-1024-Standard',
        'USE1-NovaCanvas-I2I-2048-Premium',
    ])('recognizes %s as a Nova Canvas rate', (usagetype) => {
        expect(legacySlug(usagetype)).toBe('novacanvas');
    });

    it('lands on the same slug the model id produces', () => {
        expect(legacySlug('USE1-NovaCanvas-T2I-1024-Standard')).toBe(
            pricingSlug('amazon.nova-canvas-v1:0'),
        );
    });

    it('reads resolution and quality as the output tier', () => {
        expect(classifyUsagetype('USE1-NovaCanvas-T2I-1024-Standard').tier).toBe('1024-standard');
        expect(classifyUsagetype('USE1-NovaCanvas-I2I-2048-Premium').tier).toBe('2048-premium');
    });

    it('does not read a tier from a token usagetype', () => {
        // `standard` also spells on-demand for tokens; only a resolution makes a tier.
        expect(classifyUsagetype('zai.glm-4.7-mantle-output-tokens-standard').tier).toBeUndefined();
    });

    it('prices T2I and I2I identically, so the task is not part of the tier', () => {
        expect(classifyUsagetype('USE1-NovaCanvas-T2I-1024-Premium').tier).toBe(
            classifyUsagetype('USE1-NovaCanvas-I2I-1024-Premium').tier,
        );
    });
});

describe('media rate shapes', () => {
    it('reads Nova Sonic speech and text tokens as different rates', () => {
        // One invocation can consume both, and AWS charges 57x more for speech input
        // than text input, so they are additive FIELDS rather than alternatives.
        expect(parseTokenSide('USE1-NovaSonic-speech-input-tokens')).toBe('speechInput');
        expect(parseTokenSide('USE1-NovaSonic-speech-output-tokens')).toBe('speechOutput');
        expect(parseTokenSide('USE1-NovaSonic-text-input-tokens')).toBe('input');
        expect(parseTokenSide('USE1-NovaSonic-text-output-tokens')).toBe('output');
    });

    it('collapses both Nova Sonic modalities onto one model', () => {
        expect(legacySlug('USE1-NovaSonic-speech-input-tokens')).toBe('novasonic');
        expect(legacySlug('USE1-NovaSonic-text-input-tokens')).toBe('novasonic');
        expect(legacySlug('USE1-NovaSonic-speech-input-tokens')).toBe(
            pricingSlug('amazon.nova-sonic-v1:0'),
        );
    });

    it('does not strip a modality word that names the model', () => {
        // `TitanEmbeddingV2-Text` puts "Text" exactly where Nova Sonic puts a modality,
        // but there it distinguishes the MODEL from Titan Embeddings G1 Image. Stripping
        // it silently unpriced a model that worked.
        expect(legacySlug('USE1-TitanEmbeddingV2-Text-input-tokens')).toBe('titanembeddingv2text');
    });

    it('reads a bare "video" unit as a per-second price', () => {
        // AWS bills Nova Reel with unit `video` at $0.08 and documents that as $0.08 per
        // SECOND of video generated. Read as one clip it would understate a 6-second
        // generation sixfold.
        expect(parseRateUnit('video')).toEqual({ family: 'seconds', per: 1 });
    });

    it('reads Nova Reel task codes as naming video', () => {
        // `USE1-NovaReel-T2V-Medfps-HDRes` never spells out "video".
        expect(classifyUsagetype('USE1-NovaReel-T2V-Medfps-HDRes').video).toBe(true);
        expect(classifyUsagetype('USE1-NovaReel-I2V-Medfps-HDRes').video).toBe(true);
        expect(legacySlug('USE1-NovaReel-T2V-Medfps-HDRes')).toBe(
            pricingSlug('amazon.nova-reel-v1:0'),
        );
    });

    it('reads a rerank search unit as a request', () => {
        // Cohere Rerank bills "per 1 search unit" — one query against up to 100
        // documents. Unrecognized, the model reported no rate at all.
        expect(parseRateUnit('Search Units')).toEqual({ family: 'requests', per: 1 });
    });

    it('does not mistake an image task code for video', () => {
        expect(classifyUsagetype('USE1-NovaCanvas-T2I-1024-Standard').video).toBeUndefined();
    });

    it('prices a compound video-in / tokens-out invocation', () => {
        // TwelveLabs Pegasus bills seconds of INPUT video plus output tokens. AWS's own
        // worked example: a 10-second video described in 2,000 tokens costs $0.0199.
        const pricing = {
            perVideoSecond: 0.00049,
            outputPer1kTokens: 0.0075,
            currency: 'USD',
            source: 'aws-price-list' as const,
        };
        const cost = calculateCost(
            { metadata: { pricing } } as never,
            { videoSeconds: 10, outputTokens: 2000 },
        );
        expect(cost.totalCost).toBeCloseTo(0.0199, 9);
    });

    it('prices a Nova Sonic turn that is part speech and part text', () => {
        const pricing = {
            inputPer1kTokens: 0.00006,
            outputPer1kTokens: 0.00024,
            speechInputPer1kTokens: 0.0034,
            speechOutputPer1kTokens: 0.0136,
            currency: 'USD',
            source: 'aws-price-list' as const,
        };
        const cost = calculateCost({ metadata: { pricing } } as never, {
            speechInputTokens: 1000,
            speechOutputTokens: 500,
            inputTokens: 200,
            outputTokens: 100,
        });
        // 0.0034 + 0.0068 + 0.000012 + 0.000024
        expect(cost.totalCost).toBeCloseTo(0.010236, 9);
    });

    it('would price a speech turn 57x too low on the text rate', () => {
        // What the single-token-rate shape did: the whole reason speech needs its own
        // field rather than being folded into `inputTokens`.
        const textOnly = calculateCost(
            { metadata: { pricing: { inputPer1kTokens: 0.00006, currency: 'USD' } } } as never,
            { inputTokens: 1000 },
        );
        expect(textOnly.totalCost).toBeCloseTo(0.00006, 9);
        expect(0.0034 / 0.00006).toBeGreaterThan(55);
    });
});

describe('legacySlug: embedding models', () => {
    it('slugs the published embedding usagetypes', () => {
        expect(legacySlug('USE1-TitanEmbeddingV2-Text-input-tokens')).toBe('titanembeddingv2text');
        expect(legacySlug('USE1-TitanEmbeddingsG1-Text-input-tokens')).toBe('titanembeddingsg1text');
    });

    it('reaches them from the model id through an alias', () => {
        // AWS lists "embedding" where the id says "embed", and moves the version.
        expect(pricingSlugCandidates('amazon.titan-embed-text-v2:0')).toContain(
            'titanembeddingv2text',
        );
        expect(pricingSlugCandidates('amazon.titan-embed-text-v1')).toContain(
            'titanembeddingsg1text',
        );
    });

    it('keeps v1 and v2 on different rates despite one normalized slug', () => {
        // Both normalize to `titanembedtext`, but AWS charges $0.0001 and $0.00002
        // per 1K. Aliasing by slug would have priced v2 at five times its rate.
        expect(pricingSlug('amazon.titan-embed-text-v1')).toBe(
            pricingSlug('amazon.titan-embed-text-v2:0'),
        );
        expect(pricingSlugCandidates('amazon.titan-embed-text-v1')).not.toEqual(
            pricingSlugCandidates('amazon.titan-embed-text-v2:0'),
        );
    });

    it('resolves the context-window suffixed ids to the same rate', () => {
        // `…-v2:0:8k` is the same model with a different context window.
        expect(pricingSlugCandidates('amazon.titan-embed-text-v2:0:8k')).toContain(
            'titanembeddingv2text',
        );
    });

    it('offers the model\u2019s own slug before any alias', () => {
        // An alias must only fill a gap, never shadow a rate AWS publishes under the
        // model's real name.
        const candidates = pricingSlugCandidates('amazon.titan-embed-text-v2:0');
        expect(candidates[0]).toBe(pricingSlug('amazon.titan-embed-text-v2:0'));
    });

    it('has no alias that points at another alias', () => {
        // A chain would make resolution order matter.
        const targets = new Set(Object.values(PRICING_SLUG_ALIASES));
        for (const key of Object.keys(PRICING_SLUG_ALIASES)) {
            expect(targets.has(key)).toBe(false);
        }
    });
});
