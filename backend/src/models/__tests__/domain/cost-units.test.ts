/**
 * Unit tests for domain/cost-units.ts — the quantity ↔ rate mapping.
 *
 * These pin the properties that decide whether an invocation is priced, priced
 * wrongly, or reported unknown: measured-zero vs absent, a rate that is not a
 * usable number, the layering of tier and billing mode, and the unit each rate is
 * quoted per.
 */

import { describe, it, expect } from 'vitest';
import {
    DEFAULT_VARIANT,
    RATE_GROUP,
    UNIT_RATE_FIELD,
    UNIT_SCALE,
    USAGE_UNITS,
    billableUnits,
    costForUnit,
    invalidQuantities,
    isKnownTier,
    isKnownVariant,
    measuredUnits,
    megapixelsOf,
    megapixelsOfSize,
    pricedUnits,
    rateFor,
    resolveRateCard,
    sumUsage,
    unitsInGroup,
} from '../../domain/cost-units.js';
import type { ModelPricing } from '../../domain/models.js';

const card = (extra: Partial<ModelPricing> = {}): ModelPricing => ({
    currency: 'USD',
    region: '*',
    ...extra,
});

describe('the unit table', () => {
    it('maps every unit to a rate field, a scale, and a rate group', () => {
        // A unit missing from any of the three resolves as "no rate" rather than as
        // an error, so the gap would surface only as an unexplained $0.
        for (const unit of USAGE_UNITS) {
            expect(UNIT_RATE_FIELD[unit]).toBeTruthy();
            expect(UNIT_SCALE[unit]).toBeGreaterThan(0);
            expect(RATE_GROUP[unit]).toBeTruthy();
        }
    });

    it('covers the sixteen units the providers bill on', () => {
        // Thirteen became fifteen when Nova Sonic showed that a speech-to-speech model
        // is billed for speech tokens at a different rate from text tokens — $0.0034
        // against $0.00006 per 1K, a 57x gap that one `inputTokens` total cannot carry.
        // Sixteen with AudioShake, which bills each task target in its own credits.
        expect(USAGE_UNITS).toHaveLength(16);
    });

    it('prices a provider credit per single credit, in a group no other domain is served', () => {
        // The provider has already applied its own rate and rounding to the count. The
        // group is deliberately not a platform dimension: under `model_audio` a
        // consumer would find no `per_second` and price the model as free.
        expect(UNIT_RATE_FIELD.credits).toBe('perCredit');
        expect(UNIT_SCALE.credits).toBe(1);
        expect(RATE_GROUP.credits).toBe('model_credits');
        expect(unitsInGroup('model_credits')).toEqual(['credits']);
        expect(costForUnit('credits', 12, 0.05)).toBeCloseTo(0.6, 10);
    });

    it('quotes per-thousand units at 1,000 and per-single units at 1', () => {
        // Tokens, characters and queries are published per thousand; images, steps
        // and seconds per single unit.
        expect(UNIT_SCALE.inputTokens).toBe(1000);
        expect(UNIT_SCALE.cacheReadTokens).toBe(1000);
        expect(UNIT_SCALE.characters).toBe(1000);
        expect(UNIT_SCALE.requests).toBe(1000);
        expect(UNIT_SCALE.images).toBe(1);
        expect(UNIT_SCALE.megapixels).toBe(1);
        expect(UNIT_SCALE.inferenceSteps).toBe(1);
        expect(UNIT_SCALE.audioSeconds).toBe(1);
        expect(UNIT_SCALE.videoSeconds).toBe(1);
        expect(UNIT_SCALE.computeSeconds).toBe(1);
        expect(UNIT_SCALE.outputs).toBe(1);
    });

    it('groups the six token units under one rate row', () => {
        // The rate GROUP is what other domains ask for over `GET /pricing/rates`, so
        // all six token rates have to arrive together or a consumer pricing a cached
        // turn, or a spoken one, would need two round trips to price one invocation.
        expect(unitsInGroup('model_tokens')).toEqual([
            'inputTokens',
            'outputTokens',
            'speechInputTokens',
            'speechOutputTokens',
            'cacheReadTokens',
            'cacheWriteTokens',
        ]);
        expect(unitsInGroup('model_images')).toEqual(['images', 'megapixels', 'inferenceSteps']);
        expect(unitsInGroup('model_audio')).toEqual(['audioSeconds']);
        expect(unitsInGroup('model_video')).toEqual(['videoSeconds']);
    });
});

describe('billableUnits and measuredUnits', () => {
    it('treats a measured zero as priceable and an absent quantity as not billable', () => {
        expect(billableUnits({ inputTokens: 10, outputTokens: 0 })).toEqual(['inputTokens']);
        expect(measuredUnits({ inputTokens: 10, outputTokens: 0 })).toEqual([
            'inputTokens',
            'outputTokens',
        ]);
        expect(billableUnits({})).toEqual([]);
    });

    it('returns units in report order', () => {
        expect(billableUnits({ videoSeconds: 5, inputTokens: 1, images: 2 })).toEqual([
            'inputTokens',
            'images',
            'videoSeconds',
        ]);
    });

    it('excludes a quantity that is not a usable number', () => {
        expect(billableUnits({ audioSeconds: Number.NaN, images: -1 })).toEqual([]);
        expect(measuredUnits({ audioSeconds: Number.NaN })).toEqual([]);
    });
});

describe('invalidQuantities', () => {
    it('reports a misread quantity instead of dropping it', () => {
        expect(invalidQuantities({ audioSeconds: -30 })).toEqual(['audioSeconds']);
        expect(invalidQuantities({ images: Number.POSITIVE_INFINITY })).toEqual(['images']);
    });

    it('says nothing about absent or zero quantities', () => {
        expect(invalidQuantities({ inputTokens: 0 })).toEqual([]);
        expect(invalidQuantities({})).toEqual([]);
    });
});

describe('rateFor and pricedUnits', () => {
    it('reads the rate field belonging to the unit', () => {
        expect(rateFor(card({ perImage: 0.04 }), 'images')).toBe(0.04);
        expect(rateFor(card({ per1kRequests: 2 }), 'requests')).toBe(2);
        expect(rateFor(card({ cacheReadPer1kTokens: 0.0003 }), 'cacheReadTokens')).toBe(0.0003);
    });

    it('treats a missing rate as no rate known', () => {
        expect(rateFor(card(), 'images')).toBeNull();
    });

    it.each([
        ['NaN', Number.NaN],
        ['Infinity', Number.POSITIVE_INFINITY],
        ['negative', -0.01],
    ])('refuses a %s rate rather than multiplying by it', (_label, value) => {
        // NaN would persist as a present cost of NaN; negative would silently reduce
        // a tenant's total.
        expect(rateFor(card({ perImage: value }), 'images')).toBeNull();
    });

    it('accepts a genuine zero rate', () => {
        expect(rateFor(card({ perImage: 0 }), 'images')).toBe(0);
    });

    it('lists every unit a card can price', () => {
        expect(pricedUnits(card({ inputPer1kTokens: 0.001, perImage: 0.04 }))).toEqual([
            'inputTokens',
            'images',
        ]);
    });
});

describe('costForUnit', () => {
    it('divides per-thousand units by their scale', () => {
        expect(costForUnit('inputTokens', 1500, 0.002)).toBeCloseTo(0.003, 8);
        expect(costForUnit('requests', 1, 2)).toBeCloseTo(0.002, 8);
    });

    it('multiplies per-single units directly', () => {
        expect(costForUnit('audioSeconds', 90, 0.0004)).toBeCloseTo(0.036, 8);
        expect(costForUnit('images', 3, 0.04)).toBeCloseTo(0.12, 8);
    });
});

describe('resolveRateCard', () => {
    const pricing = card({
        perImage: 0.01,
        tiers: { 'premium-1024x1024': { perImage: 0.02 } },
        variants: { batch: { perImage: 0.005 } },
    });

    it('returns the base card when no conditions are named', () => {
        expect(resolveRateCard(pricing).perImage).toBe(0.01);
        expect(resolveRateCard(pricing, { variant: DEFAULT_VARIANT }).perImage).toBe(0.01);
    });

    it('layers base ← tier ← mode', () => {
        expect(resolveRateCard(pricing, { tier: 'premium-1024x1024' }).perImage).toBe(0.02);
        expect(resolveRateCard(pricing, { variant: 'batch' }).perImage).toBe(0.005);
        expect(
            resolveRateCard(pricing, { tier: 'premium-1024x1024', variant: 'batch' }).perImage,
        ).toBe(0.005);
    });

    it('inherits rates a table does not override', () => {
        // A batch row carrying only halved token rates must not unprice the model's
        // image rate.
        const model = card({
            inputPer1kTokens: 0.003,
            perImage: 0.04,
            variants: { batch: { inputPer1kTokens: 0.0015 } },
        });
        const resolved = resolveRateCard(model, { variant: 'batch' });

        expect(resolved.inputPer1kTokens).toBe(0.0015);
        expect(resolved.perImage).toBe(0.04);
    });

    it('distinguishes a known mode from a known tier', () => {
        // A mode is strict (the caller refuses an unknown one); a tier is not.
        expect(isKnownVariant(pricing, 'batch')).toBe(true);
        expect(isKnownVariant(pricing, 'flex')).toBe(false);
        expect(isKnownVariant(pricing, DEFAULT_VARIANT)).toBe(true);
        expect(isKnownTier(pricing, 'premium-1024x1024')).toBe(true);
        expect(isKnownTier(pricing, 'standard-512x512')).toBe(false);
        expect(isKnownTier(pricing, undefined)).toBe(false);
    });
});

describe('megapixels', () => {
    it('converts pixel dimensions to megapixels', () => {
        expect(megapixelsOf(1024, 1024)).toBeCloseTo(1.048576, 6);
        expect(megapixelsOfSize('1024x1024')).toBeCloseTo(1.048576, 6);
        expect(megapixelsOfSize(' 512 × 512 ')).toBeCloseTo(0.262144, 6);
    });

    it('returns null rather than inventing an area', () => {
        // An invented megapixel count is a wrong charge; an absent one reads as
        // unmeasured.
        expect(megapixelsOfSize(undefined)).toBeNull();
        expect(megapixelsOfSize('large')).toBeNull();
        expect(megapixelsOf(0, 1024)).toBeNull();
        expect(megapixelsOf(Number.NaN, 512)).toBeNull();
    });
});

describe('sumUsage', () => {
    it('adds quantities across attempts, because every attempt billed', () => {
        expect(sumUsage([{ audioSeconds: 90 }, { audioSeconds: 45 }])).toEqual({
            audioSeconds: 135,
        });
    });

    it('does not manufacture a zero for a unit nobody measured', () => {
        expect(sumUsage([{}, {}])).toEqual({});
        expect(sumUsage([])).toEqual({});
    });

    it('keeps a unit measured by only one attempt', () => {
        expect(sumUsage([{ inputTokens: 10 }, { images: 2 }])).toEqual({
            inputTokens: 10,
            images: 2,
        });
    });
});
