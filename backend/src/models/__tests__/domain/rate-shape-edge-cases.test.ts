/**
 * Regression tests for defects found during pre-deployment review of this branch.
 *
 * All three were latent rather than live — no model in the current catalog triggers
 * them — which is exactly why they needed pinning: nothing in the existing suite
 * would have noticed when one started to matter.
 */

import { describe, it, expect } from 'vitest';
import { parseRateUnit, parseTokenSide } from '../../domain/cost-units.js';
import { resolvePricing } from '../../domain/pricing.js';
import { calculateCost } from '../../domain/cost-calculator.js';

describe('speech modality must sit adjacent to the token side', () => {
    it('reads the Nova Sonic spellings', () => {
        expect(parseTokenSide('USE1-NovaSonic-speech-input-tokens')).toBe('speechInput');
        expect(parseTokenSide('USE1-NovaSonic-speech-output-tokens')).toBe('speechOutput');
        expect(parseTokenSide('USE1-NovaSonic-text-input-tokens')).toBe('input');
    });

    it('does not treat a model NAMED for speech as billing speech tokens', () => {
        // A bare `includes('speech')` swept these up. The consequence is not a missing
        // rate but a misplaced one: the model's input/output prices land in the speech
        // fields, leaving its base card with no token rate, so it reports unpriced
        // while usage is measured in ordinary tokens.
        expect(parseTokenSide('USE1-SomeSpeechModel-input-tokens')).toBe('input');
        expect(parseTokenSide('USE1-SomeSpeechModel-output-tokens')).toBe('output');
        expect(parseTokenSide('fal-ai/elevenlabs/speech-to-text input tokens')).toBe('input');
    });
});

describe('the bare video unit is per second, compound video units are not', () => {
    it('reads exactly "video" as a duration', () => {
        // AWS bills Nova Reel with unit `video` and documents it as per second.
        expect(parseRateUnit('video')).toEqual({ family: 'seconds', per: 1 });
        expect(parseRateUnit('videos')).toEqual({ family: 'seconds', per: 1 });
    });

    it('leaves a compound video unit unrecognized rather than guessing', () => {
        // "Videos Processed" reads as a COUNT. Pricing a 30-second clip per second when
        // it is billed per video would be thirty times wrong, so an unrecognized unit
        // reports unpriced instead — the safe direction.
        expect(parseRateUnit('Videos Processed')).toBeNull();
        expect(parseRateUnit('Input Videos')).toBeNull();
    });

    it('still lets "video seconds" take the duration branch', () => {
        expect(parseRateUnit('video seconds')).toEqual({ family: 'seconds', per: 1 });
        expect(parseRateUnit('video minutes')).toEqual({ family: 'seconds', per: 60 });
    });
});

describe('a tiered model with no base-tier price still prices', () => {
    const tierOnly = {
        'x.model': {
            rates: {},
            tiers: {
                '2048-standard': { perImage: 0.06 },
                '2048-premium': { perImage: 0.08 },
            },
            source: 'aws-price-list' as const,
        },
    };

    it('falls back to the cheapest tier when no tier is named', () => {
        // The base card is seeded from `1024-standard`, which this model does not
        // publish. Without the fallback the card resolves EMPTY and the invocation
        // reports UNPRICED_UNIT while the rates sit unread in the tier tables.
        const p = resolvePricing('x.model', tierOnly as never, { region: 'us-east-1' });
        const c = calculateCost({ metadata: { pricing: p } } as never, { images: 1 });
        expect(c.totalCost).toBe(0.06);
    });

    it('still honours a named tier over the fallback', () => {
        const p = resolvePricing('x.model', tierOnly as never, { region: 'us-east-1' });
        const c = calculateCost({ metadata: { pricing: p } } as never, { images: 1 }, {
            tier: '2048-premium',
        });
        expect(c.totalCost).toBe(0.08);
    });

    it('never overwrites a base price the provider published', () => {
        const withBase = {
            'y.model': {
                rates: { perImage: 0.04 },
                tiers: { cheap: { perImage: 0.01 } },
                source: 'aws-price-list' as const,
            },
        };
        const p = resolvePricing('y.model', withBase as never, { region: 'us-east-1' });
        expect(p?.perImage).toBe(0.04);
    });

    it('applies to an operator override as well as a provider rate', () => {
        // The fallback lives in the one resolution funnel, so every source benefits.
        const p = resolvePricing('z.model', {}, {
            region: 'us-east-1',
            overrides: [
                {
                    providerModelId: 'z.model',
                    region: 'us-east-1',
                    effectiveFrom: '2020-01-01T00:00:00Z',
                    tiers: { big: { perImage: '0.5' } },
                } as never,
            ],
        });
        expect(p?.perImage).toBe(0.5);
        expect(p?.source).toBe('operator-override');
    });
});
