/**
 * Unit tests for domain/rate-extraction.ts — reading rates out of a provider's own
 * payload.
 *
 * These pin the two things that decide whether a fetched rate is usable: that a
 * price is only taken when its UNIT is stated (a bare number could be per image,
 * per megapixel or per second, and guessing is how a confidently wrong total is
 * produced), and that an unreadable payload is REPORTED rather than silently
 * yielding nothing.
 */

import { describe, it, expect } from 'vitest';
import { extractRates, hasRates } from '../../domain/rate-extraction.js';

describe('extractRates — sibling form', () => {
    it('reads an amount whose unit is stated beside it', () => {
        const { rates } = extractRates({ price: '0.025', unit: 'per megapixel' });

        expect(rates.perMegapixel).toBeCloseTo(0.025, 8);
    });

    it('reads a nested pricing block', () => {
        const { rates } = extractRates({
            endpoint_id: 'fal-ai/flux/dev',
            pricing: { amount: 0.04, unit: 'image' },
        });

        expect(rates.perImage).toBeCloseTo(0.04, 8);
    });

    it('converts a per-1M token price into the per-1k field', () => {
        const { rates } = extractRates({
            pricing: { input: { price: '3.00', unit: 'per 1M tokens' } },
        });

        expect(rates.inputPer1kTokens).toBeCloseTo(0.003, 8);
    });

    it('converts a per-minute duration into the per-second field', () => {
        // Providers quote audio per minute; the rate is stored per second so pricing
        // is one multiplication with no hidden factor of 60.
        const { perSecondUnattributed } = extractRates({ price: '0.0060', unit: 'per minute' });

        expect(perSecondUnattributed).toBeCloseTo(0.0001, 8);
    });

    it('files GPU time as compute seconds, not as media seconds', () => {
        // A duration is only media time when it describes media. "GPU second" is the
        // machine's time, and pricing a transcription at a GPU rate is a wrong number.
        const { rates, perSecondUnattributed } = extractRates({
            price: '0.00111',
            unit: 'per GPU second',
        });

        expect(rates.perComputeSecond).toBeCloseTo(0.00111, 8);
        expect(perSecondUnattributed).toBeUndefined();
    });
});

describe('extractRates — key-encoded form', () => {
    it('reads the unit out of the key', () => {
        const { rates } = extractRates({
            price_per_image: '0.04',
            price_per_step: 0.00013,
        });

        expect(rates.perImage).toBeCloseTo(0.04, 8);
        expect(rates.perInferenceStep).toBeCloseTo(0.00013, 8);
    });

    it('reads a per-1k-character TTS rate', () => {
        const { rates } = extractRates({ cost_per_1k_characters: '0.016' });

        expect(rates.per1kCharacters).toBeCloseTo(0.016, 8);
    });

    it('reads a per-1000-query rerank rate', () => {
        const { rates } = extractRates({ price_per_1k_queries: '2.00' });

        expect(rates.per1kRequests).toBeCloseTo(2, 8);
    });
});

describe('extractRates — token sides', () => {
    it('distinguishes input from output', () => {
        const { rates } = extractRates({
            pricing: {
                input_price_per_1k_tokens: '0.003',
                output_price_per_1k_tokens: '0.015',
            },
        });

        expect(rates.inputPer1kTokens).toBeCloseTo(0.003, 8);
        expect(rates.outputPer1kTokens).toBeCloseTo(0.015, 8);
    });

    it('never prices a cached token as a full input token', () => {
        // "cached_input_tokens" contains the word "input", so a plain side match would
        // bill a cache read at roughly ten times its real rate.
        const { rates } = extractRates({
            cached_input_price_per_1k_tokens: '0.0003',
            input_price_per_1k_tokens: '0.003',
        });

        expect(rates.cacheReadPer1kTokens).toBeCloseTo(0.0003, 8);
        expect(rates.inputPer1kTokens).toBeCloseTo(0.003, 8);
    });

    it('reads the side from the enclosing key when the leaf cannot carry it', () => {
        const { rates } = extractRates({
            pricing: { output: { price: '0.015', unit: '1K tokens' } },
        });

        expect(rates.outputPer1kTokens).toBeCloseTo(0.015, 8);
    });

    it('refuses a token price whose side is unstated', () => {
        // Charging an output rate as input is a wrong number, not a partial one.
        const { rates, uninterpreted } = extractRates({ price_per_1k_tokens: '0.01' });

        expect(rates.inputPer1kTokens).toBeUndefined();
        expect(rates.outputPer1kTokens).toBeUndefined();
        expect(uninterpreted.length).toBeGreaterThan(0);
    });
});

describe('extractRates — what it refuses', () => {
    it('does not treat a number with no unit as a rate', () => {
        // 0.025 could be per image, per megapixel or per second. Guessing which is how
        // a confidently wrong total gets produced.
        const extracted = extractRates({ price: '0.025' });

        expect(hasRates(extracted)).toBe(false);
        expect(extracted.uninterpreted).toContain('root.price');
    });

    it('ignores fields that are not amounts', () => {
        const extracted = extractRates({
            endpoint_id: 'fal-ai/flux/dev',
            display_name: 'FLUX.1 [dev]',
            tags: ['image', 'fast'],
            thumbnail_url: 'https://example.test/x.png',
        });

        expect(hasRates(extracted)).toBe(false);
    });

    it('refuses an empty or non-numeric amount rather than reading it as free', () => {
        // `Number('')` is 0, and a rate of 0 asserts the model costs nothing.
        expect(hasRates(extractRates({ price_per_image: '' }))).toBe(false);
        expect(hasRates(extractRates({ price_per_image: 'contact us' }))).toBe(false);
        expect(hasRates(extractRates({ price_per_image: -1 }))).toBe(false);
    });

    it('keeps the lowest of two spellings of one duration price', () => {
        // A payload that states the same price twice states one price; taking the
        // larger would overstate every second of every invocation.
        const { perSecondUnattributed } = extractRates({
            a: { price: '0.06', unit: 'per minute' },
            b: { price: '0.0009', unit: 'per second' },
        });

        expect(perSecondUnattributed).toBeCloseTo(0.0009, 8);
    });

    it('survives a payload with cycles-free deep nesting without hanging', () => {
        let deep: Record<string, unknown> = { price_per_image: '0.04' };
        for (let i = 0; i < 20; i += 1) deep = { nested: deep };

        // Bounded depth: a rate buried deeper than the bound is simply not found,
        // which is reported, rather than costing the whole sync its time budget.
        expect(() => extractRates(deep)).not.toThrow();
    });
});

describe('extractRates — the live false positive it must never repeat', () => {
    /**
     * Run against the live Fireworks catalog (298 models), an earlier version of this
     * function produced `perInferenceStep: 198000000000` for
     * `accounts/fireworks/models/step-3p7-flash-nvfp4`. Two causes, both closed:
     * it read `baseModelDetails.parameterCount` as an amount, and read the unit
     * "step" out of the MODEL NAME. One invented rate is worse than a hundred
     * missing ones — a missing rate reports unknown, an invented one reports a
     * confident charge that is nonsense.
     */
    const fireworksEntry = {
        name: 'accounts/fireworks/models/step-3p7-flash-nvfp4',
        contextLength: 262144,
        trainingContextLength: 65536,
        defaultDraftTokenCount: 0,
        calibrated: true,
        baseModelDetails: {
            checkpointFormat: 'HUGGINGFACE',
            modelType: 'step3p7',
            parameterCount: '198000000000',
            worldSize: 1,
        },
    };

    it('extracts nothing from a real Fireworks model entry', () => {
        const extracted = extractRates(fireworksEntry, fireworksEntry.name);

        expect(hasRates(extracted)).toBe(false);
    });

    it('never reads a unit out of the model id', () => {
        // A model called "…-step-…", "…-second-…" or "…-image-…" must not lend its
        // words to a number found elsewhere in the payload.
        const extracted = extractRates(
            { name: 'vendor/models/fast-step-image-second', price: '0.5' },
            'vendor/models/fast-step-image-second',
        );

        expect(hasRates(extracted)).toBe(false);
    });

    it('does not treat an operational number as money', () => {
        // parameterCount, contextLength and friends are numeric and enormous. A rate
        // requires the KEY to say it is money, or an explicit unit beside it.
        const extracted = extractRates({
            contextLength: 262144,
            parameterCount: '198000000000',
            defaultDraftTokenCount: 0,
        });

        expect(hasRates(extracted)).toBe(false);
    });

    it('still reads a value+unit pair whose key is not money-like', () => {
        // The escape hatch stays open: an explicit unit sibling is evidence enough,
        // which is how a provider that names the field `value` is still read.
        const { rates } = extractRates({ value: '0.04', unit: 'per image' });

        expect(rates.perImage).toBeCloseTo(0.04, 8);
    });
});
