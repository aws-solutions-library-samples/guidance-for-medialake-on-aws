/**
 * Unit tests for domain/pricing.ts — hybrid pricing resolution.
 *
 * Tests: curated authority, Price List fill-in, null when unknown,
 * change detection (change-only writes), id normalization, slug matching.
 */

import { describe, it, expect } from 'vitest';
import {
    resolvePricing,
    pricingChanged,
    provenanceChanged,
    baseProviderModelId,
    pricingSlug,
    type ProviderRate,
} from '../domain/pricing.js';
import type { ModelPricing } from '../domain/models.js';

describe('baseProviderModelId', () => {
    it('strips context-window and multimodal suffixes', () => {
        expect(baseProviderModelId('anthropic.claude-3-haiku-20240307-v1:0:200k')).toBe(
            'anthropic.claude-3-haiku-20240307-v1:0',
        );
        expect(baseProviderModelId('amazon.nova-lite-v1:0:24k')).toBe('amazon.nova-lite-v1:0');
        expect(baseProviderModelId('amazon.nova-premier-v1:0:mm')).toBe('amazon.nova-premier-v1:0');
    });

    it('leaves a base id (version :0) untouched', () => {
        expect(baseProviderModelId('amazon.nova-lite-v1:0')).toBe('amazon.nova-lite-v1:0');
    });
});

describe('pricingSlug', () => {
    it('compacts a providerModelId to the Price List slug', () => {
        expect(pricingSlug('anthropic.claude-3-haiku-20240307-v1:0')).toBe('claude3haiku');
        expect(pricingSlug('amazon.nova-lite-v1:0')).toBe('novalite');
        expect(pricingSlug('meta.llama3-1-8b-instruct-v1:0')).toBe('llama318b');
    });

    describe('a cross-region profile is the same model', () => {
        // Bedrock addresses cross-region inference with a routing prefix, so the
        // same model arrives as both "anthropic.x" and "us.anthropic.x". Dropping
        // only up to the FIRST dot left the routed form as "anthropicclaude…",
        // which matches no Price List key — and a miss resolves as
        // no-rate-known, so those invocations were recorded unpriced and vanished
        // from every cost total rather than failing visibly.
        it.each([
            ['us', 'us.anthropic.claude-3-haiku-20240307-v1:0'],
            ['eu', 'eu.anthropic.claude-3-haiku-20240307-v1:0'],
            ['apac', 'apac.anthropic.claude-3-haiku-20240307-v1:0'],
        ])('%s routing prefix slugs the same as the plain id', (_label, routed) => {
            expect(pricingSlug(routed)).toBe(pricingSlug('anthropic.claude-3-haiku-20240307-v1:0'));
            expect(pricingSlug(routed)).toBe('claude3haiku');
        });
    });
});

describe('provenanceChanged', () => {
    const base: ModelPricing = {
        inputPer1kTokens: 1,
        outputPer1kTokens: 2,
        currency: 'USD',
        source: 'aws-price-list',
        region: 'us-east-1',
    };

    it('an identical rate resolved for another region is a provenance change', () => {
        // The catalog row carries no region in its key, so it holds one rate per
        // model. When two regions resolve the same number, rate-only change
        // detection skipped the write and the row kept claiming the previous
        // region indefinitely — the field that exists to stop a reader
        // misattributing a rate was itself misattributing it.
        expect(provenanceChanged(base, { ...base, region: 'eu-west-1' })).toBe(true);
        expect(pricingChanged(base, { ...base, region: 'eu-west-1' })).toBe(false);
    });

    it('a rate that moved to a curated override is a provenance change', () => {
        expect(provenanceChanged(base, { ...base, source: 'operator-override' })).toBe(true);
    });

    it('an unchanged row is not a provenance change', () => {
        expect(provenanceChanged(base, { ...base })).toBe(false);
    });

    it('a first-ever rate is not a provenance change', () => {
        // pricingChanged already reports it, and reporting both would double-count.
        expect(provenanceChanged(undefined, base)).toBe(false);
    });

    it('no resolved rate is never a provenance change', () => {
        expect(provenanceChanged(base, null)).toBe(false);
    });
});

describe('resolvePricing region provenance', () => {
    it('a Price List rate records the region it was asked for', () => {
        const result = resolvePricing(
            'anthropic.claude-3-haiku-20240307-v1:0',
            { claude3haiku: { rates: { inputPer1kTokens: 1, outputPer1kTokens: 2 } } },
            { region: 'eu-west-1' },
        );
        expect(result?.region).toBe('eu-west-1');
    });
});

describe('resolvePricing', () => {
    it('uses the override (authoritative) even when a Price List rate exists', () => {
        // Claude output rates are absent from the Price List API entirely, so an
        // override must win rather than merely fill a gap.
        const priceList: Record<string, ProviderRate> = {
            claude3haiku: { rates: { inputPer1kTokens: 9.99, outputPer1kTokens: 9.99 } },
        };
        const result = resolvePricing('anthropic.claude-3-haiku-20240307-v1:0', priceList, {
            region: 'us-east-1',
            overrides: [
                {
                    providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0',
                    region: '*',
                    inputPer1kTokens: '0.00025',
                    outputPer1kTokens: '0.00125',
                    effectiveFrom: '2024-01-01T00:00:00Z',
                },
            ],
        });
        expect(result).not.toBeNull();
        expect(result?.source).toBe('operator-override');
        expect(result?.inputPer1kTokens).toBe(0.00025);
    });

    it('matches an override by base id, ignoring context-window suffix', () => {
        const result = resolvePricing('anthropic.claude-3-haiku-20240307-v1:0:200k', {}, {
            region: 'us-east-1',
            overrides: [
                {
                    providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0',
                    region: '*',
                    inputPer1kTokens: '0.00025',
                    outputPer1kTokens: '0.00125',
                    effectiveFrom: '2024-01-01T00:00:00Z',
                },
            ],
        });
        expect(result?.source).toBe('operator-override');
    });

    it('falls back to the Price List rate with provenance when not curated', () => {
        const priceList: Record<string, ProviderRate> = {
            mistral7b: {
                rates: { inputPer1kTokens: 0.00015, outputPer1kTokens: 0.0002 },
                effectiveDate: '2026-06-01',
            },
        };
        const result = resolvePricing('mistral.mistral-7b-instruct-v0:2', priceList, {
            region: 'us-east-1',
        });
        expect(result?.source).toBe('aws-price-list');
        expect(result?.inputPer1kTokens).toBe(0.00015);
        expect(result?.priceListEffectiveDate).toBe('2026-06-01');
    });

    it('returns null when neither curated nor Price List knows the model', () => {
        expect(resolvePricing('madeup.model-v1:0', {}, { region: 'us-east-1' })).toBeNull();
    });

    it('stamps a Price List rate with the region it was fetched for', () => {
        // The catalog holds one rate per model with no region in its key, so
        // without this the reader cannot tell "the eu-west-1 rate" from "the
        // rate" — and get-rates would serve one region's price as another's.
        const priceList: Record<string, ProviderRate> = {
            claudesonnet46: { rates: { inputPer1kTokens: 0.0033, outputPer1kTokens: 0.0165 } },
        };
        const result = resolvePricing('anthropic.claude-sonnet-4-6', priceList, {
            region: 'eu-west-1',
        });
        expect(result?.region).toBe('eu-west-1');
    });

    it("stamps an override with the override's OWN region, not the region asked about", () => {
        // A wildcard override applies everywhere. Recording it as specific to the
        // region that happened to resolve it would make it unusable in every other
        // region, which is the opposite of what a wildcard is for.
        const overrides = [
            {
                providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0',
                region: '*',
                inputPer1kTokens: '0.00025',
                outputPer1kTokens: '0.00125',
                currency: 'USD',
                effectiveFrom: '2024-01-01T00:00:00Z',
                source: 'operator-override' as const,
            },
        ];
        const result = resolvePricing('anthropic.claude-3-haiku-20240307-v1:0', {}, {
            region: 'ap-southeast-2',
            overrides,
        });
        expect(result?.source).toBe('operator-override');
        expect(result?.region).toBe('*');
    });

    it('stamps a region-specific override with that region', () => {
        const overrides = [
            {
                providerModelId: 'anthropic.claude-sonnet-4-6',
                region: 'eu-west-1',
                inputPer1kTokens: '0.004',
                outputPer1kTokens: '0.02',
                currency: 'USD',
                effectiveFrom: '2024-01-01T00:00:00Z',
                source: 'operator-override' as const,
            },
        ];
        const result = resolvePricing('anthropic.claude-sonnet-4-6', {}, {
            region: 'eu-west-1',
            overrides,
        });
        expect(result?.region).toBe('eu-west-1');
        expect(result?.inputPer1kTokens).toBe(0.004);
    });

    describe('a malformed override rate', () => {
        const override = (extra: Record<string, unknown>) => [
            {
                providerModelId: 'anthropic.claude-sonnet-4-6',
                region: '*',
                inputPer1kTokens: '0.004',
                outputPer1kTokens: '0.02',
                currency: 'USD',
                effectiveFrom: '2024-01-01T00:00:00Z',
                source: 'operator-override' as const,
                ...extra,
            },
        ];

        const resolve = (extra: Record<string, unknown>) =>
            resolvePricing(
                'anthropic.claude-sonnet-4-6',
                // Keyed by the SLUG, which is what resolvePricing looks up. The
                // previous key ('anthropic-claude-sonnet-4-6') is not in the slug
                // keyspace at all, so the Price List entry could never be found
                // and the "does not fall back" assertion below passed for the
                // wrong reason — there was nothing to fall back to.
                { claudesonnet46: { rates: { inputPer1kTokens: 1, outputPer1kTokens: 2 } } },
                { region: 'us-east-1', overrides: override(extra) },
            );

        it.each([
            ['a non-numeric input rate', { inputPer1kTokens: 'four thousandths' }],
            ['a non-numeric output rate', { outputPer1kTokens: 'abc' }],
            ['an empty input rate', { inputPer1kTokens: '' }],
            ['a whitespace-only output rate', { outputPer1kTokens: '  ' }],
            ['an undefined output rate', { outputPer1kTokens: undefined }],
            ['a negative input rate', { inputPer1kTokens: '-0.004' }],
        ])('reads as no-rate-known for %s', (_label, extra) => {
            // NaN would resolve as a perfectly valid ModelPricing, be persisted by
            // sync-pricing, and then multiply into a per-invocation cost — NaN
            // cost rather than PRICING_UNAVAILABLE, which is the exact "wrong
            // number" outcome this function promises to avoid. An EMPTY rate is
            // the same class of problem in the opposite direction: Number('') is
            // 0, so an absent rate would price the model as free.
            expect(resolve(extra)).toBeNull();
        });

        it('does not silently fall back to the Price List rate', () => {
            // An override exists to SHADOW the API rate. Pricing at the rate an
            // operator declared wrong would be worse than reporting unknown, and
            // the Price List entry above is deliberately present to prove the
            // fallback is not taken.
            expect(resolve({ inputPer1kTokens: 'abc' })).toBeNull();
        });

        it('a zero rate is still a real rate, not a malformed one', () => {
            // A genuinely free model.
            const result = resolve({ inputPer1kTokens: '0', outputPer1kTokens: '0' });
            expect(result?.inputPer1kTokens).toBe(0);
            expect(result?.source).toBe('operator-override');
        });
    });

    describe('a media-priced override', () => {
        const mediaOverride = (rates: Record<string, unknown>) => [
            {
                providerModelId: 'amazon.titan-image-generator-v2:0',
                region: '*',
                currency: 'USD',
                effectiveFrom: '2024-01-01T00:00:00Z',
                source: 'operator-override' as const,
                ...rates,
            },
        ];

        const resolveMedia = (rates: Record<string, unknown>) =>
            resolvePricing('amazon.titan-image-generator-v2:0', {}, {
                region: 'us-east-1',
                overrides: mediaOverride(rates),
            });

        it('prices a model that has no token rate at all', () => {
            // An image model's tokens are not a quantity that exists. Requiring a
            // token pair here forced an operator to write 0, which asserts free
            // tokens rather than none — and left the images themselves unpriced.
            const result = resolveMedia({ perImage: '0.04' });

            expect(result?.perImage).toBe(0.04);
            expect(result?.inputPer1kTokens).toBeUndefined();
            expect(result?.source).toBe('operator-override');
        });

        it('carries several media rates on one row', () => {
            const result = resolveMedia({ perAudioSecond: '0.0004', perVideoSecond: '0.002' });

            expect(result?.perAudioSecond).toBe(0.0004);
            expect(result?.perVideoSecond).toBe(0.002);
        });

        it.each([
            ['non-numeric', { perImage: 'four cents' }],
            ['empty', { perImage: '' }],
            ['negative', { perImage: '-0.04' }],
        ])('reads a %s media rate as no-rate-known', (_label, rates) => {
            expect(resolveMedia(rates)).toBeNull();
        });

        it('rejects a row that names a model and a window but no rate', () => {
            // Nothing to shadow with. Returning it would assert a priced model
            // whose every dimension resolves unpriced.
            expect(resolveMedia({})).toBeNull();
        });

        it('still rejects a half-supplied token pair alongside a media rate', () => {
            expect(resolveMedia({ perImage: '0.04', inputPer1kTokens: '0.001' })).toBeNull();
        });
    });
});

describe('pricingChanged', () => {
    const rate = (i: number, o: number): ModelPricing => ({
        inputPer1kTokens: i,
        outputPer1kTokens: o,
        currency: 'USD',
        region: 'us-east-1',
    });

    it('is true on first pricing (no current)', () => {
        expect(pricingChanged(undefined, rate(0.001, 0.002))).toBe(true);
    });

    it('is false when the rate is unchanged (prevents daily re-logging)', () => {
        expect(pricingChanged(rate(0.001, 0.002), rate(0.001, 0.002))).toBe(false);
    });

    it('is true when input or output rate moves', () => {
        expect(pricingChanged(rate(0.001, 0.002), rate(0.0015, 0.002))).toBe(true);
        expect(pricingChanged(rate(0.001, 0.002), rate(0.001, 0.003))).toBe(true);
    });

    it('never overwrites an existing rate with a null resolution', () => {
        expect(pricingChanged(rate(0.001, 0.002), null)).toBe(false);
    });

    it('detects a media rate change, not only a token one', () => {
        // While this compared two token fields, a corrected perImage resolved,
        // compared equal, and was never written — so the catalog kept serving the
        // rate an operator had already replaced.
        const region = 'us-east-1';
        const current: ModelPricing = { currency: 'USD', perImage: 0.04, region };
        expect(pricingChanged(current, { currency: 'USD', perImage: 0.05, region })).toBe(true);
        expect(pricingChanged(current, { currency: 'USD', perImage: 0.04, region })).toBe(false);
    });

    it('detects a newly-added media rate on an otherwise unchanged row', () => {
        expect(
            pricingChanged(rate(0.001, 0.002), {
                ...rate(0.001, 0.002),
                perAudioSecond: 0.0004,
            }),
        ).toBe(true);
    });
});



/**
 * The override mechanism is load-bearing, and its original justification is not.
 *
 * The docstring used to say the Price List "does not expose Claude output-token
 * rates ... so Claude cannot be priced from the API at all". That has inverted —
 * the API now prices the newest Claude models and omits the older ones — and a
 * stale rationale is exactly what invites someone to delete the mechanism. So the
 * property pinned here is the one that actually matters: without an override, a
 * model the Price List does not carry has NO rate.
 */
describe('overrides are required, not decorative', () => {
    const seedShaped = {
        providerModelId: 'amazon.nova-lite-v1:0',
        region: '*',
        inputPer1kTokens: '0.00006',
        outputPer1kTokens: '0.00024',
        currency: 'USD',
        effectiveFrom: '2024-01-01T00:00:00Z',
        source: 'operator-override' as const,
    };

    it('a model absent from the Price List has no rate without its override', () => {
        // An empty priceList is the real situation for all 12 seeded models: the
        // API carries none of them.
        expect(resolvePricing('amazon.nova-lite-v1:0', {}, { region: 'us-east-1' })).toBeNull();
    });

    it('the same model is priced once its override exists', () => {
        const result = resolvePricing(
            'amazon.nova-lite-v1:0',
            {},
            { region: 'us-east-1', overrides: [seedShaped] },
        );
        expect(result?.inputPer1kTokens).toBe(0.00006);
        expect(result?.outputPer1kTokens).toBe(0.00024);
        expect(result?.source).toBe('operator-override');
    });

    it('an override still wins over a Price List rate for the same model', () => {
        // Precedence, unchanged: a curated correction exists to shadow the API.
        const result = resolvePricing(
            'amazon.nova-lite-v1:0',
            { novalite: { rates: { inputPer1kTokens: 9, outputPer1kTokens: 9 } } },
            { region: 'us-east-1', overrides: [seedShaped] }
        );
        expect(result?.inputPer1kTokens).toBe(0.00006);
    });

    it('the effectiveFrom floor covers data older than the rate was curated', () => {
        // The floor is deliberately earlier than any fact this platform can hold.
        // Raising it above an existing fact would unprice that fact.
        const early = resolvePricing('amazon.nova-lite-v1:0', {}, {
            region: 'us-east-1',
            overrides: [seedShaped],
            at: '2024-06-01T00:00:00Z',
        });
        expect(early?.source).toBe('operator-override');
    });

    it('a fact BEFORE the floor is unpriced rather than priced at a guess', () => {
        const before = resolvePricing('amazon.nova-lite-v1:0', {}, {
            region: 'us-east-1',
            overrides: [seedShaped],
            at: '2023-01-01T00:00:00Z',
        });
        expect(before).toBeNull();
    });
});
