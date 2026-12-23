/**
 * AudioShake pricing: provider-reported credits at an operator-set USD rate.
 *
 * AudioShake bills each task target in its own credits — already rounded to whole
 * minutes at the account's negotiated rate — and publishes no USD price. So the only
 * rate source is an operator override carrying `perCredit`, and the properties that
 * matter are: the override is accepted on every path that reads one, `credits ×
 * perCredit` is the charge, and without a rate the cost is an explicit unknown —
 * never $0, which would read as a free model in every report.
 *
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getProviderModel = vi.fn();
vi.mock('../../infra/catalog-repository.js', () => ({
    getProviderModel: (...args: unknown[]) => getProviderModel(...args),
}));

import { calculateCost } from '../../domain/cost-calculator.js';
import { RATE_FIELDS, resolvePricing, type PriceOverride } from '../../domain/pricing.js';
import { ModelMetadataSchema } from '../../api/models.js';
import { priceJob } from '../../workers/async-job-worker/price-job.js';
import type { ModelPricing } from '../../domain/models.js';
import type { JobPayload } from '../../infra/sqs-client.js';

const AT = '2026-10-14T00:00:00Z';
const override = (rates: Partial<PriceOverride>): PriceOverride =>
    ({
        providerModelId: 'vocals',
        region: '*',
        effectiveFrom: '2026-01-01T00:00:00Z',
        ...rates,
    }) as PriceOverride;
// The calculator reads only the rate fields, so the test cards leave out the provenance `region`.
const priced = (pricing?: Omit<ModelPricing, 'region'>) => ({
    metadata: { pricing: pricing && { ...pricing, region: '*' } },
});
const payload = { tenantId: 't1', jobId: 'j1', provider: 'audioshake', providerModelId: 'vocals' } as unknown as JobPayload;

beforeEach(() => getProviderModel.mockReset());

describe('the perCredit rate is settable wherever an operator sets a rate', () => {
    it('is a rate field the override parser and the override writer both read', () => {
        // RATE_FIELDS is what `parseRateCard` and `putPriceOverride`'s validation
        // iterate; a field missing from it can be written and never read.
        expect(RATE_FIELDS).toContain('perCredit');
    });

    it('resolves from an operator override with no provider rate at all', () => {
        const pricing = resolvePricing(
            'vocals',
            {},
            { region: 'us-east-1', overrides: [override({ perCredit: '0.05' })], at: AT },
        );
        expect(pricing).toMatchObject({ perCredit: 0.05, source: 'operator-override' });
    });

    it('leaves an AudioShake model unpriced (null), never guessed, without an override', () => {
        expect(
            resolvePricing('vocals', {}, { region: 'us-east-1', overrides: [], at: AT }),
        ).toBeNull();
    });

    it('survives the API metadata schema instead of being stripped by Zod', () => {
        const parsed = ModelMetadataSchema.parse({ pricing: { perCredit: 0.05 } });
        expect(parsed.pricing?.perCredit).toBe(0.05);
    });
});

describe('calculateCost — credits', () => {
    it('prices credits × perCredit', () => {
        const cost = calculateCost(priced({ currency: 'USD', perCredit: 0.05 }), { credits: 12 }, {
            expected: ['credits'],
        });
        expect(cost.totalCost).toBeCloseTo(0.6, 10);
        expect(cost.appliedRates).toEqual({ credits: 0.05 });
    });

    it('records audio seconds beside the credits without charging them twice', () => {
        // The credits already price the processed minutes; the seconds are measured for
        // the usage view, and a card with no per-second rate must not void the total.
        const cost = calculateCost(
            priced({ currency: 'USD', perCredit: 0.05 }),
            { credits: 3, audioSeconds: 150 },
            { expected: ['credits'] },
        );
        expect(cost.totalCost).toBeCloseTo(0.15, 10);
        expect(cost.unratedUnits).toEqual(['audioSeconds']);
    });

    it('is PRICING_UNAVAILABLE, not $0, when the model has no rate card', () => {
        const cost = calculateCost(priced(undefined), { credits: 12 }, { expected: ['credits'] });
        expect(cost.totalCost).toBeNull();
        expect(cost.reason).toBe('PRICING_UNAVAILABLE');
    });

    it('is UNPRICED_UNIT, not $0, when the card has rates but no perCredit', () => {
        const cost = calculateCost(
            priced({ currency: 'USD', perAudioSecond: 0.001 }),
            { credits: 12 },
            { expected: ['credits'] },
        );
        expect(cost.totalCost).toBeNull();
        expect(cost.reason).toBe('UNPRICED_UNIT');
        expect(cost.unpricedUnits).toEqual(['credits']);
    });
});

describe('priceJob — an AudioShake job', () => {
    it('prices the job from the catalog row’s perCredit', async () => {
        getProviderModel.mockResolvedValue({
            pricing: { currency: 'USD', perCredit: 0.05, source: 'operator-override' },
        });
        const cost = await priceJob(payload, { credits: 20, audioSeconds: 600 }, { expected: ['credits'] });
        expect(cost.totalCost).toBeCloseTo(1, 10);
    });

    it('stays explicitly unknown when no operator has set a rate', async () => {
        getProviderModel.mockResolvedValue({});
        const cost = await priceJob(payload, { credits: 20 }, { expected: ['credits'] });
        expect(cost.totalCost).toBeNull();
        expect(cost.reason).toBe('PRICING_UNAVAILABLE');
    });
});
