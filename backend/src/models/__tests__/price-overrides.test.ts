/**
 * Tests for region-keyed price overrides with effective windows.
 *
 * These pin the three things that a compiled-in rate table could not do:
 * correct a price without a deploy, differ per region, and schedule a change
 * that activates itself. The last one replaces a code comment that said "bump"
 * on a specific date — a mechanism that depended on a human reading it.
 *
 */

import { existsSync, readFileSync } from 'node:fs';
import { describe, it, expect } from 'vitest';
import {
    ANY_REGION,
    resolveOverride,
    resolvePricing,
    type PriceOverride,
} from '../domain/pricing.js';

const MODEL = 'anthropic.claude-sonnet-4-5-20250929-v1:0';

function override(partial: Partial<PriceOverride> = {}): PriceOverride {
    return {
        providerModelId: MODEL,
        region: ANY_REGION,
        inputPer1kTokens: '0.003',
        outputPer1kTokens: '0.015',
        effectiveFrom: '2024-01-01T00:00:00Z',
        ...partial,
    };
}

describe('resolveOverride', () => {
    describe('effective windows', () => {
        it('ignores a rate whose window has not opened', () => {
            const future = override({ effectiveFrom: '2027-01-01T00:00:00Z' });
            expect(resolveOverride([future], MODEL, 'us-east-1', '2026-08-11T00:00:00Z')).toBeNull();
        });

        it('ignores a rate whose window has closed', () => {
            const expired = override({ effectiveTo: '2026-01-01T00:00:00Z' });
            expect(
                resolveOverride([expired], MODEL, 'us-east-1', '2026-08-11T00:00:00Z'),
            ).toBeNull();
        });

        it('treats effectiveTo as exclusive', () => {
            const row = override({ effectiveTo: '2026-09-01T00:00:00Z' });
            expect(resolveOverride([row], MODEL, 'us-east-1', '2026-08-31T23:59:59Z')).not.toBeNull();
            expect(resolveOverride([row], MODEL, 'us-east-1', '2026-09-01T00:00:00Z')).toBeNull();
        });

        it('treats effectiveFrom as inclusive', () => {
            const row = override({ effectiveFrom: '2026-09-01T00:00:00Z' });
            expect(resolveOverride([row], MODEL, 'us-east-1', '2026-09-01T00:00:00Z')).not.toBeNull();
        });

        it('a scheduled step-up activates itself with no deploy', () => {
            // The real case this replaces: an introductory rate of $2/$10 per 1M
            // through 2026-08-31, stepping up to $3/$15 on 2026-09-01. Both rows
            // are stored once, up front.
            const rows = [
                override({
                    inputPer1kTokens: '0.002',
                    outputPer1kTokens: '0.010',
                    effectiveFrom: '2026-01-01T00:00:00Z',
                    effectiveTo: '2026-09-01T00:00:00Z',
                    note: 'introductory',
                }),
                override({
                    inputPer1kTokens: '0.003',
                    outputPer1kTokens: '0.015',
                    effectiveFrom: '2026-09-01T00:00:00Z',
                    note: 'standard',
                }),
            ];
            expect(
                resolveOverride(rows, MODEL, 'us-east-1', '2026-08-31T12:00:00Z')?.note,
            ).toBe('introductory');
            expect(
                resolveOverride(rows, MODEL, 'us-east-1', '2026-09-02T12:00:00Z')?.note,
            ).toBe('standard');
        });

        it('prefers the latest already-started window', () => {
            const rows = [
                override({ effectiveFrom: '2024-01-01T00:00:00Z', note: 'old' }),
                override({ effectiveFrom: '2026-06-01T00:00:00Z', note: 'current' }),
                override({ effectiveFrom: '2027-06-01T00:00:00Z', note: 'future' }),
            ];
            expect(resolveOverride(rows, MODEL, 'us-east-1', '2026-08-11T00:00:00Z')?.note).toBe(
                'current',
            );
        });
    });

    describe('regions', () => {
        it('a regional rate shadows the wildcard', () => {
            // Bedrock prices differ by region; without this an eu-west-1
            // invocation is priced with us-east-1 rates.
            const rows = [
                override({ region: ANY_REGION, note: 'global' }),
                override({ region: 'eu-west-1', note: 'eu' }),
            ];
            expect(resolveOverride(rows, MODEL, 'eu-west-1')?.note).toBe('eu');
            expect(resolveOverride(rows, MODEL, 'us-east-1')?.note).toBe('global');
        });

        it('a rate for a different region does not leak', () => {
            const rows = [override({ region: 'eu-west-1' })];
            expect(resolveOverride(rows, MODEL, 'ap-southeast-2')).toBeNull();
        });

        it('a newer wildcard does not beat an older regional rate', () => {
            // Specificity wins over recency: a regional row exists precisely to
            // override the global one, so a global refresh must not undo it.
            const rows = [
                override({ region: 'eu-west-1', effectiveFrom: '2024-01-01T00:00:00Z', note: 'eu' }),
                override({
                    region: ANY_REGION,
                    effectiveFrom: '2026-08-01T00:00:00Z',
                    note: 'global-newer',
                }),
            ];
            expect(resolveOverride(rows, MODEL, 'eu-west-1')?.note).toBe('eu');
        });
    });

    describe('model matching', () => {
        it('matches on the base id, ignoring a context-window suffix', () => {
            expect(resolveOverride([override()], `${MODEL}:200k`, 'us-east-1')).not.toBeNull();
        });

        it('does not match a different model', () => {
            expect(resolveOverride([override()], 'amazon.nova-pro-v1:0', 'us-east-1')).toBeNull();
        });
    });

    it('returns null for an empty override set rather than throwing', () => {
        expect(resolveOverride([], MODEL, 'us-east-1')).toBeNull();
    });
});

describe('resolvePricing with overrides', () => {
    it('keeps decimal rates exact through the string representation', () => {
        // Rates are stored as strings so a decimal never passes through a float
        // on its way in.
        const result = resolvePricing(MODEL, {}, {
            region: 'us-east-1',
            overrides: [override({ inputPer1kTokens: '0.000035' })],
        });
        expect(result?.inputPer1kTokens).toBe(0.000035);
    });

    it('honours the region when choosing the rate', () => {
        const result = resolvePricing(MODEL, {}, {
            region: 'eu-west-1',
            overrides: [
                override({ region: ANY_REGION, inputPer1kTokens: '0.003' }),
                override({ region: 'eu-west-1', inputPer1kTokens: '0.0035' }),
            ],
        });
        expect(result?.inputPer1kTokens).toBe(0.0035);
    });

    it('falls through to the Price List when no override applies', () => {
        const result = resolvePricing(
            'mistral.mistral-7b-instruct-v0:2',
            { mistral7b: { rates: { inputPer1kTokens: 0.00015, outputPer1kTokens: 0.0002 } } },
            { region: 'us-east-1', overrides: [override()] },
        );
        expect(result?.source).toBe('aws-price-list');
    });

    it('returns null when neither source knows the rate', () => {
        // Better than a wrong number: the caller records the consumption with
        // PRICING_UNAVAILABLE rather than implying it was free.
        expect(resolvePricing('some.unlisted-model', {}, { region: 'us-east-1' })).toBeNull();
    });

    it('respects a closed window and falls through', () => {
        const result = resolvePricing(
            MODEL,
            {},
            {
                region: 'us-east-1',
                overrides: [override({ effectiveTo: '2025-01-01T00:00:00Z' })],
                at: '2026-08-11T00:00:00Z',
            },
        );
        expect(result).toBeNull();
    });

    it('carries the override currency', () => {
        const result = resolvePricing(MODEL, {}, {
            region: 'us-east-1',
            overrides: [override({ currency: 'EUR' })],
        });
        expect(result?.currency).toBe('EUR');
    });
});

describe('exactly one file in this repository states a price', () => {
    it('confines price literals to the seed file', () => {
        // The rule is no longer "nothing ships a price" — `domain/price-seed.ts` holds
        // the rates a provider PUBLISHES but does not expose through its rate API. It
        // is the only such file, and it is the weakest source, so a published rate
        // always displaces it.
        //
        // This guard is what keeps that exception from spreading: a decimal that looks
        // like a USD rate anywhere else in the pricing domain would be a price this
        // repo ships without the provenance, precedence or review the seed file
        // requires.
        for (const module of ['../domain/pricing.ts', '../domain/cost-calculator.ts']) {
            const source = readFileSync(new URL(module, import.meta.url), 'utf8');
            const code = source
                // Strip comments, which legitimately discuss example rates.
                .replace(/\/\*[\s\S]*?\*\//g, '')
                .replace(/\/\/.*$/gm, '');
            expect(code, `${module} must not carry rate literals`).not.toMatch(/\b0\.\d{3,}\b/);
        }
    });

    it('has no loose seed JSON beside the typed one', () => {
        // A JSON blob carries no required `source` or `note`, so a number could land
        // with no citation — which is the difference between a seed and a guess.
        expect(existsSync(new URL('../domain/price-overrides.seed.json', import.meta.url))).toBe(
            false,
        );
    });

    it('resolves no rate at all when neither an override nor a provider API has one', () => {
        // The honest default: unpriced, which the calculator reports as an explicit
        // unknown rather than as a plausible number. A model with no seed still
        // resolves to nothing.
        expect(resolvePricing('anthropic.claude-3-haiku-20240307-v1:0', {}, { region: 'us-east-1' })).toBeNull();
    });
});
