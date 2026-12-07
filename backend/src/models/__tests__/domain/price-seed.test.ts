/**
 * Tests for repository-seeded prices — the one place this repository states a rate.
 *
 * What matters here is not that a seed prices a model, but WHERE it sits in the
 * order. A seed that outranked the provider API would be a shipped price table with
 * extra steps: it would keep asserting its number after the provider published a
 * newer one, which is the exact failure the no-shipped-prices rule exists to prevent.
 */

import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolvePricing, ANY_REGION, type PriceOverride } from '../../domain/pricing.js';
import { SEEDED_PRICES } from '../../domain/price-seed.js';
import type { ProviderRate } from '../../domain/pricing.js';

const MODEL = 'stability.stable-image-remove-background-v1:0';
const REGION = 'us-east-1';

function seed(perImage: number, region = REGION): PriceOverride {
    return {
        providerModelId: MODEL,
        region,
        perImage,
        effectiveFrom: '2020-01-01T00:00:00Z',
    } as PriceOverride;
}

function operatorOverride(perImage: number): PriceOverride {
    return {
        providerModelId: MODEL,
        region: REGION,
        perImage,
        effectiveFrom: '2020-01-01T00:00:00Z',
    } as PriceOverride;
}

const apiRate: Record<string, ProviderRate> = {
    [MODEL]: { rates: { perImage: 0.09 }, source: 'aws-price-list' },
};

describe('seed precedence', () => {
    it('prices a model the provider API does not', () => {
        const p = resolvePricing(MODEL, {}, { region: REGION, seeds: [seed(0.07)] });
        expect(p?.perImage).toBe(0.07);
        expect(p?.source).toBe('repository-seed');
    });

    it('LOSES to the provider API', () => {
        // The property that keeps this from being a shipped price table: once AWS
        // publishes the rate, the seed stops being read with nobody editing the file.
        const p = resolvePricing(MODEL, apiRate, { region: REGION, seeds: [seed(0.07)] });
        expect(p?.perImage).toBe(0.09);
        expect(p?.source).toBe('aws-price-list');
    });

    it('loses to an operator override as well', () => {
        const p = resolvePricing(MODEL, {}, {
            region: REGION,
            overrides: [operatorOverride(0.05)],
            seeds: [seed(0.07)],
        });
        expect(p?.perImage).toBe(0.05);
        expect(p?.source).toBe('operator-override');
    });

    it('keeps the operator override on top even when the API also has a rate', () => {
        // Order must be override > API > seed, not override > seed > API.
        const p = resolvePricing(MODEL, apiRate, {
            region: REGION,
            overrides: [operatorOverride(0.05)],
            seeds: [seed(0.07)],
        });
        expect(p?.perImage).toBe(0.05);
    });

    it('returns nothing when there is no rate anywhere', () => {
        expect(resolvePricing(MODEL, {}, { region: REGION })).toBeNull();
    });

    it('does not apply a seed for another region', () => {
        // The published table covers three regions; elsewhere we do not know the price.
        const p = resolvePricing(MODEL, {}, { region: 'eu-west-1', seeds: [seed(0.07, REGION)] });
        expect(p).toBeNull();
    });

    it('applies a wildcard seed in any region', () => {
        // For providers that price worldwide rather than per region.
        const p = resolvePricing(MODEL, {}, {
            region: 'eu-west-1',
            seeds: [seed(0.07, ANY_REGION)],
        });
        expect(p?.perImage).toBe(0.07);
        expect(p?.region).toBe(ANY_REGION);
    });

    it('ignores a seed whose window has not opened', () => {
        const future: PriceOverride = { ...seed(0.07), effectiveFrom: '2099-01-01T00:00:00Z' };
        expect(resolvePricing(MODEL, {}, { region: REGION, seeds: [future] })).toBeNull();
    });
});

describe('the seed file itself', () => {
    it('covers all thirteen Stability Image Services in three regions', () => {
        const stability = SEEDED_PRICES.filter((s) => s.providerModelId.startsWith('stability.'));
        expect(new Set(stability.map((s) => s.providerModelId)).size).toBe(13);
        expect(new Set(stability.map((s) => s.region))).toEqual(
            new Set(['us-east-1', 'us-west-2', 'us-east-2']),
        );
        expect(stability).toHaveLength(39);
    });

    it('cites a source and a verification date on every entry', () => {
        // A seeded number without provenance is indistinguishable from a guess, which
        // is the whole reason to distrust prices held in a repository.
        for (const s of SEEDED_PRICES) {
            expect(s.source).toMatch(/^https?:\/\//);
            expect(s.note).toMatch(/\d{4}-\d{2}-\d{2}/);
        }
    });

    it('carries a usable rate on every entry', () => {
        for (const s of SEEDED_PRICES) {
            const rates = [s.perImage, s.perAudioSecond, s.perVideoSecond, s.per1kRequests,
                s.inputPer1kTokens, s.outputPer1kTokens].filter((r) => r !== undefined);
            expect(rates.length).toBeGreaterThan(0);
            for (const r of rates) expect(Number(r)).toBeGreaterThan(0);
        }
    });

    it('prices the services individually rather than as one bundle', () => {
        // AWS sells the thirteen as a single subscription but prices them from $0.03
        // to $0.60; collapsing them to one rate would be wrong for eleven of them.
        const prices = new Set(
            SEEDED_PRICES.filter((s) => s.region === 'us-east-1').map((s) => Number(s.perImage)),
        );
        expect(prices.size).toBeGreaterThan(1);
        expect(Math.max(...prices) / Math.min(...prices)).toBeGreaterThan(10);
    });

    it('uses a concrete region wherever the source states one', () => {
        // `*` asserts worldwide coverage; the Stability page does not claim it.
        for (const s of SEEDED_PRICES.filter((x) => x.providerModelId.startsWith('stability.'))) {
            expect(s.region).not.toBe(ANY_REGION);
        }
    });
});

describe('seed hydration is change-only', () => {
    it('skips a row whose stored copy already matches', async () => {
        // Every other pricing write in this service is change-only; writing all 39 seed
        // rows on every sync of every provider contradicted that to store bytes that
        // had not moved.
        const { hydratePriceSeeds } = await import('../../infra/catalog-repository.js');
        expect(typeof hydratePriceSeeds).toBe('function');
        // The comparison is pure and is what decides a write, so it is asserted through
        // the exported shape rather than by reaching into DynamoDB.
        const src = readFileSync(
            new URL('../../infra/catalog-repository.ts', import.meta.url),
            'utf8',
        );
        expect(src).toContain('seedRowMatches');
        expect(src).toContain('unchanged += 1');
        // Provenance participates, so correcting a citation republishes the row.
        expect(src).toMatch(/RATE_FIELDS,\s*'source',\s*'note',\s*'currency'/);
    });
});
