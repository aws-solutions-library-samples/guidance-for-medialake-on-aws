/**
 * Unit tests for domain/cost-calculator.ts — pricing across every billing unit.
 *
 * The properties under test are the ones that decide whether a charge is reported,
 * reported wrongly, or reported unknown: the formula per unit, the four distinct
 * unknown reasons, billing-mode strictness, and tier fallback.
 *
 */

import { describe, it, expect } from 'vitest';
import { calculateCost, accumulateCosts, sumMoney } from '../domain/cost-calculator.js';
import type { CostResult, ModelPricing, ResolvedModel } from '../domain/models.js';

// ── Helpers ───────────────────────────────────────────────────────────

function makeModel(pricing?: Partial<ModelPricing>): ResolvedModel {
    return {
        modelId: 'test-model',
        type: 'model',
        tenantId: 'tenant-1',
        providerId: 'bedrock',
        providerModelId: 'anthropic.claude-3',
        region: 'us-east-1',
        displayName: 'Test',
        description: '',
        capabilities: ['chat'],
        inputModalities: ['TEXT'],
        outputModalities: ['TEXT'],
        supportsStreaming: false,
        supportsAsyncJobs: false,
        status: 'active',
        tags: [],
        metadata: pricing ? { pricing: { currency: 'USD', region: '*', ...pricing } } : {},
        deprecation: null,
        createdBy: 'user-1',
        createdAt: '2025-01-01T00:00:00Z',
        updatedAt: '2025-01-01T00:00:00Z',
        version: 1,
    };
}

const TOKENS = { inputPer1kTokens: 0.003, outputPer1kTokens: 0.015 };

// ── Tokens ────────────────────────────────────────────────────────────

describe('calculateCost — tokens', () => {
    it('computes (input/1000 × inputRate) + (output/1000 × outputRate)', () => {
        const result = calculateCost(makeModel(TOKENS), { inputTokens: 1000, outputTokens: 500 });

        expect(result.totalCost).toBeCloseTo(0.0105, 6);
        expect(result.currency).toBe('USD');
        expect(result.reason).toBeUndefined();
    });

    it('prices a measured zero without needing anything else', () => {
        const result = calculateCost(makeModel(TOKENS), { inputTokens: 1200, outputTokens: 0 });

        expect(result.totalCost).toBeCloseTo(0.0036, 6);
    });

    it('handles large token counts exactly', () => {
        const result = calculateCost(makeModel(TOKENS), {
            inputTokens: 100_000,
            outputTokens: 50_000,
        });

        expect(result.totalCost).toBeCloseTo(1.05, 6);
    });

    it('treats a genuine zero rate as a rate, not a missing one', () => {
        const result = calculateCost(makeModel({ inputPer1kTokens: 0, outputPer1kTokens: 0 }), {
            inputTokens: 1000,
            outputTokens: 1000,
        });

        expect(result.totalCost).toBe(0);
        expect(result.reason).toBeUndefined();
    });

    it('prices cache-read and cache-write tokens at their own rates', () => {
        // The rates differ by an order of magnitude in each direction, which is why
        // folding them into inputTokens (or dropping them, as this service did)
        // misprices every cached prompt.
        const result = calculateCost(
            makeModel({
                ...TOKENS,
                cacheReadPer1kTokens: 0.0003,
                cacheWritePer1kTokens: 0.00375,
            }),
            {
                inputTokens: 1000,
                outputTokens: 200,
                cacheReadTokens: 10_000,
                cacheWriteTokens: 2000,
            },
        );

        // 0.003 + 0.003 + 0.003 + 0.0075
        expect(result.totalCost).toBeCloseTo(0.0165, 8);
        expect(result.appliedRates?.cacheReadTokens).toBe(0.0003);
        expect(result.appliedRates?.cacheWriteTokens).toBe(0.00375);
    });

    it('reports cache tokens as unpriced rather than pricing them as input', () => {
        // The invoke path DECLARES a cache unit whenever the provider reported one,
        // because reported means billed. A model with no cache rate then reports the
        // amount unknown instead of charging the prompt as though it had no cache.
        const result = calculateCost(
            makeModel(TOKENS),
            { inputTokens: 1000, outputTokens: 100, cacheReadTokens: 50_000 },
            { expected: ['inputTokens', 'outputTokens', 'cacheReadTokens'] },
        );

        expect(result.totalCost).toBeNull();
        expect(result.reason).toBe('UNPRICED_UNIT');
        expect(result.unpricedUnits).toEqual(['cacheReadTokens']);
    });
});

// ── Media and per-call units ──────────────────────────────────────────

describe('calculateCost — non-token units', () => {
    it('prices audio by the second', () => {
        const result = calculateCost(makeModel({ perAudioSecond: 0.0004 }), { audioSeconds: 90 });

        expect(result.totalCost).toBeCloseTo(0.036, 8);
        expect(result.appliedRates).toEqual({ audioSeconds: 0.0004 });
    });

    it('does NOT report a transcription as free when only token rates exist', () => {
        // The regression this design exists for. A token-priced model asked to
        // explain 90 seconds of audio used to multiply 0 tokens by its rate and
        // return exactly $0 — indistinguishable from a call that cost nothing.
        const result = calculateCost(makeModel(TOKENS), { audioSeconds: 90 });

        expect(result.totalCost).toBeNull();
        expect(result.reason).toBe('UNPRICED_UNIT');
        expect(result.unpricedUnits).toEqual(['audioSeconds']);
    });

    it('prices images per image', () => {
        const result = calculateCost(makeModel({ perImage: 0.04 }), { images: 3 });

        expect(result.totalCost).toBeCloseTo(0.12, 8);
    });

    it('prices image output by megapixel where that is the unit', () => {
        // The fal FLUX family charges by area, so a 2 MP render costs twice a 1 MP
        // one from the same endpoint — a difference an image COUNT cannot express.
        const result = calculateCost(makeModel({ perMegapixel: 0.025 }), { megapixels: 2.097 });

        expect(result.totalCost).toBeCloseTo(0.0524, 4);
    });

    it('prices diffusion steps where that is the unit', () => {
        const result = calculateCost(makeModel({ perInferenceStep: 0.00013 }), {
            inferenceSteps: 30,
        });

        expect(result.totalCost).toBeCloseTo(0.0039, 8);
    });

    it('prices video by the second', () => {
        const result = calculateCost(makeModel({ perVideoSecond: 0.08 }), { videoSeconds: 6 });

        expect(result.totalCost).toBeCloseTo(0.48, 8);
    });

    it('prices text-to-speech per 1,000 characters', () => {
        const result = calculateCost(makeModel({ per1kCharacters: 0.016 }), { characters: 2500 });

        expect(result.totalCost).toBeCloseTo(0.04, 8);
    });

    it('prices GPU-time endpoints per compute second', () => {
        const result = calculateCost(makeModel({ perComputeSecond: 0.00111 }), {
            computeSeconds: 12.5,
        });

        expect(result.totalCost).toBeCloseTo(0.0138_75, 8);
    });

    it('prices a rerank query per 1,000 requests', () => {
        // Cohere Rerank on Bedrock is published per 1,000 queries and consumes no
        // tokens at all; before `requests` existed it recorded a zeroed token pair
        // and therefore cost exactly $0.
        const result = calculateCost(makeModel({ per1kRequests: 2 }), { requests: 1 });

        expect(result.totalCost).toBeCloseTo(0.002, 8);
    });

    it('sums every unit a mixed invocation consumed', () => {
        const result = calculateCost(
            makeModel({ inputPer1kTokens: 0.002, outputPer1kTokens: 0.008, perImage: 0.01 }),
            { inputTokens: 2000, outputTokens: 500, images: 2 },
        );

        // 0.004 + 0.004 + 0.02
        expect(result.totalCost).toBeCloseTo(0.028, 8);
        expect(result.appliedRates).toEqual({
            inputTokens: 0.002,
            outputTokens: 0.008,
            images: 0.01,
        });
    });

    it('names every DECLARED unit it could not price, not just the first', () => {
        const result = calculateCost(
            makeModel({ perImage: 0.04 }),
            { images: 1, audioSeconds: 30, videoSeconds: 10 },
            { expected: ['images', 'audioSeconds', 'videoSeconds'] },
        );

        expect(result.totalCost).toBeNull();
        expect(result.unpricedUnits).toEqual(['audioSeconds', 'videoSeconds']);
    });

    it('charges what the model bills on and reports an unrated side quantity', () => {
        // The regression this rule exists for: the image paths measure megapixels
        // whenever a request states a size, and a model priced PER IMAGE is fully
        // priceable on the unit it bills on. Voiding the total because a second
        // quantity was measured would make a priceable invocation report unknown
        // purely because more was recorded.
        const result = calculateCost(
            makeModel({ perImage: 0.04 }),
            { images: 2, megapixels: 2.097 },
            { expected: ['images'] },
        );

        expect(result.totalCost).toBeCloseTo(0.08, 8);
        expect(result.unratedUnits).toEqual(['megapixels']);
        expect(result.reason).toBeUndefined();
    });

    it('still reports unknown when NOTHING measured could be priced', () => {
        // No declaration, and the card prices none of what was measured: charging the
        // empty sum would report $0 for real work.
        const result = calculateCost(makeModel(TOKENS), { audioSeconds: 90, images: 2 });

        expect(result.totalCost).toBeNull();
        expect(result.reason).toBe('UNPRICED_UNIT');
        expect(result.unpricedUnits).toEqual(['images', 'audioSeconds']);
    });

    it('does not require a rate for a unit the invocation never consumed', () => {
        // An image model carries no token rate, and must not need one.
        const result = calculateCost(makeModel({ perImage: 0.04 }), { images: 1 });

        expect(result.totalCost).toBeCloseTo(0.04, 8);
        expect(result.reason).toBeUndefined();
    });

    it('records only the rates it actually applied', () => {
        const result = calculateCost(makeModel({ ...TOKENS, perImage: 0.04 }), { images: 1 });

        expect(result.appliedRates).toEqual({ images: 0.04 });
    });
});

// ── The four ways an amount is unknown ────────────────────────────────

describe('calculateCost — unknown amounts are never zero', () => {
    it('PRICING_UNAVAILABLE when the model has no rate card', () => {
        const result = calculateCost(makeModel(), { inputTokens: 500, outputTokens: 200 });

        expect(result.totalCost).toBeNull();
        expect(result.reason).toBe('PRICING_UNAVAILABLE');
    });

    it('USAGE_UNAVAILABLE when a declared billable unit was never measured', () => {
        // A text embedding whose provider returned no token count. Pricing it at $0
        // would report an arbitrarily large corpus as free.
        const result = calculateCost(makeModel({ inputPer1kTokens: 0.0001 }), {}, {
            expected: ['inputTokens'],
        });

        expect(result.totalCost).toBeNull();
        expect(result.reason).toBe('USAGE_UNAVAILABLE');
        expect(result.unpricedUnits).toEqual(['inputTokens']);
    });

    it('USAGE_UNAVAILABLE when nothing was measured and nothing declared', () => {
        // A provider that reported no consumption at all. $0 here is the silent-free
        // outcome the whole design exists to prevent.
        const result = calculateCost(makeModel(TOKENS), {});

        expect(result.totalCost).toBeNull();
        expect(result.reason).toBe('USAGE_UNAVAILABLE');
    });

    it('USAGE_UNAVAILABLE when a measured quantity is only a floor', () => {
        // One of two videos came back without clip ranges: the 8 seconds are real,
        // but pricing them as the total understates the charge while looking whole.
        const result = calculateCost(
            makeModel({ perVideoSecond: 0.002 }),
            { videoSeconds: 8 },
            { expected: ['videoSeconds'], incomplete: ['videoSeconds'] },
        );

        expect(result.totalCost).toBeNull();
        expect(result.reason).toBe('USAGE_UNAVAILABLE');
        expect(result.unpricedUnits).toEqual(['videoSeconds']);
    });

    it('prices normally once the declared unit is actually reported', () => {
        const result = calculateCost(
            makeModel({ inputPer1kTokens: 0.0001 }),
            { inputTokens: 5000 },
            { expected: ['inputTokens'] },
        );

        expect(result.totalCost).toBeCloseTo(0.0005, 8);
    });

    it.each([
        ['a negative duration', { audioSeconds: -30 }],
        ['a NaN token count', { inputTokens: Number.NaN }],
        ['an infinite image count', { images: Number.POSITIVE_INFINITY }],
    ])('USAGE_INVALID for %s', (_label, usage) => {
        const result = calculateCost(
            makeModel({ ...TOKENS, perImage: 0.04, perAudioSecond: 0.0004 }),
            usage,
        );

        expect(result.totalCost).toBeNull();
        expect(result.reason).toBe('USAGE_INVALID');
    });

    it('refuses a NaN rate rather than producing a NaN cost', () => {
        const result = calculateCost(makeModel({ perImage: Number.NaN }), { images: 2 });

        expect(result.totalCost).toBeNull();
        expect(result.reason).toBe('UNPRICED_UNIT');
    });
});

// ── Billing modes and output tiers ────────────────────────────────────

describe('calculateCost — modes and tiers', () => {
    const batchModel = makeModel({
        ...TOKENS,
        variants: { batch: { inputPer1kTokens: 0.0015, outputPer1kTokens: 0.0075 } },
    });

    it('prices a batch job from the batch table', () => {
        const result = calculateCost(
            batchModel,
            { inputTokens: 1000, outputTokens: 1000 },
            { variant: 'batch' },
        );

        expect(result.totalCost).toBeCloseTo(0.009, 8);
        expect(result.variant).toBe('batch');
    });

    it('refuses to price a batch job at on-demand rates', () => {
        // Silently falling back would report double the truth.
        const result = calculateCost(
            makeModel(TOKENS),
            { inputTokens: 1000, outputTokens: 1000 },
            { variant: 'batch' },
        );

        expect(result.totalCost).toBeNull();
        expect(result.reason).toBe('PRICING_UNAVAILABLE');
        expect(result.variant).toBe('batch');
    });

    it('inherits base rates a variant table does not override', () => {
        const model = makeModel({
            ...TOKENS,
            perImage: 0.04,
            variants: { batch: { inputPer1kTokens: 0.0015, outputPer1kTokens: 0.0075 } },
        });
        const result = calculateCost(model, { images: 2 }, { variant: 'batch' });

        expect(result.totalCost).toBeCloseTo(0.08, 8);
    });

    it('prices a tier from its own table when the model has one', () => {
        const model = makeModel({
            perImage: 0.008,
            tiers: { 'premium-1024x1024': { perImage: 0.02 } },
        });
        const result = calculateCost(model, { images: 2 }, { tier: 'premium-1024x1024' });

        expect(result.totalCost).toBeCloseTo(0.04, 8);
        expect(result.tier).toBe('premium-1024x1024');
    });

    it('falls back to the base rate for a tier the model does not price separately', () => {
        // Unlike a billing mode, most endpoints charge one rate for every tier, so an
        // unknown tier is not a reason to report the cost unknown.
        const result = calculateCost(makeModel({ perImage: 0.008 }), { images: 2 }, {
            tier: 'standard-512x512',
        });

        expect(result.totalCost).toBeCloseTo(0.016, 8);
        expect(result.tier).toBeUndefined();
    });

    it('applies a mode discount on top of the tier that was rendered', () => {
        const model = makeModel({
            perImage: 0.01,
            tiers: { 'premium-1024x1024': { perImage: 0.02 } },
            variants: { batch: { perImage: 0.005 } },
        });
        const result = calculateCost(model, { images: 1 }, {
            tier: 'premium-1024x1024',
            variant: 'batch',
        });

        expect(result.totalCost).toBeCloseTo(0.005, 8);
    });
});

// ── accumulateCosts ───────────────────────────────────────────────────

describe('accumulateCosts', () => {
    it('sums totalCost across attempts, because every attempt billed', () => {
        const costs: CostResult[] = [
            { totalCost: 0.003, currency: 'USD' },
            { totalCost: 0.005, currency: 'USD' },
            { totalCost: 0.002, currency: 'USD' },
        ];

        expect(accumulateCosts(costs).totalCost).toBeCloseTo(0.01, 6);
    });

    it('returns null when any attempt is unknown', () => {
        const costs: CostResult[] = [
            { totalCost: 0.003, currency: 'USD' },
            { totalCost: null, currency: 'USD', reason: 'PRICING_UNAVAILABLE' },
        ];
        const result = accumulateCosts(costs);

        expect(result.totalCost).toBeNull();
        expect(result.reason).toBe('PRICING_UNAVAILABLE');
    });

    it('reports the unpriced unit rather than a generic missing-pricing reason', () => {
        const costs: CostResult[] = [
            {
                totalCost: null,
                currency: 'USD',
                reason: 'UNPRICED_UNIT',
                unpricedUnits: ['audioSeconds'],
            },
            { totalCost: 0.002, currency: 'USD' },
        ];
        const result = accumulateCosts(costs);

        expect(result.reason).toBe('UNPRICED_UNIT');
        expect(result.unpricedUnits).toEqual(['audioSeconds']);
    });

    it('carries the rate snapshot and mode of the attempts it summed', () => {
        const costs: CostResult[] = [
            {
                totalCost: 0.024,
                currency: 'USD',
                appliedRates: { audioSeconds: 0.0004 },
                variant: 'on-demand',
            },
            { totalCost: 0.036, currency: 'USD', appliedRates: { audioSeconds: 0.0004 } },
        ];
        const result = accumulateCosts(costs);

        expect(result.totalCost).toBeCloseTo(0.06, 6);
        expect(result.appliedRates).toEqual({ audioSeconds: 0.0004 });
        expect(result.variant).toBe('on-demand');
    });

    it('is unknown for no attempts at all', () => {
        const result = accumulateCosts([]);

        expect(result.totalCost).toBeNull();
        expect(result.reason).toBe('USAGE_UNAVAILABLE');
    });

    it('returns the single attempt unchanged', () => {
        expect(accumulateCosts([{ totalCost: 0.007, currency: 'USD' }]).totalCost).toBeCloseTo(
            0.007,
            6,
        );
    });
});

// ── Float money math ──────────────────────────────────────────────────

describe('money sums are free of float drift', () => {
    it('adds two token charges to exactly 0.3 (0.1 + 0.2 is 0.30000000000000004 in floats)', () => {
        const result = calculateCost(makeModel({ inputPer1kTokens: 0.1, outputPer1kTokens: 0.2 }), {
            inputTokens: 1000,
            outputTokens: 1000,
        });

        expect(result.totalCost).toBe(0.3);
    });

    it('adds 0.1 + 0.7 to exactly 0.8 (floats give 0.7999999999999999)', () => {
        const result = calculateCost(makeModel({ inputPer1kTokens: 0.1, outputPer1kTokens: 0.7 }), {
            inputTokens: 1000,
            outputTokens: 1000,
        });

        expect(result.totalCost).toBe(0.8);
    });

    it('accumulates ten 0.1 attempts to exactly 1', () => {
        const costs: CostResult[] = Array.from({ length: 10 }, () => ({
            totalCost: 0.1,
            currency: 'USD',
        }));

        expect(accumulateCosts(costs).totalCost).toBe(1);
    });

    it('accumulates 0.1 + 0.2 to exactly 0.3', () => {
        const costs: CostResult[] = [
            { totalCost: 0.1, currency: 'USD' },
            { totalCost: 0.2, currency: 'USD' },
        ];

        expect(accumulateCosts(costs).totalCost).toBe(0.3);
    });

    it('keeps a sub-cent charge intact and a zero sum at zero', () => {
        expect(sumMoney([0.000003, 0.0000045])).toBe(0.0000075);
        expect(sumMoney([])).toBe(0);
        expect(sumMoney([0, 0])).toBe(0);
    });

    it('does not lose a tiny charge next to a large one', () => {
        expect(sumMoney([1e6, 0.000001, -1e6])).toBe(0.000001);
    });

    it('passes a non-finite amount through rather than hiding it', () => {
        expect(sumMoney([1, Infinity])).toBe(Infinity);
        expect(sumMoney([1, NaN])).toBeNaN();
    });
});
