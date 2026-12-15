import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { JobPayload } from '../../infra/sqs-client.js';

const getProviderModel = vi.hoisted(() => vi.fn());
const fetchSageMakerHostingPrice = vi.hoisted(() => vi.fn());

vi.mock('../../infra/catalog-repository.js', () => ({ getProviderModel }));
vi.mock('../../infra/compute-pricing.js', () => ({ fetchSageMakerHostingPrice }));

const { priceJob, resetHostingPriceCache } = await import(
    '../../workers/async-job-worker/price-job.js'
);

const PAYLOAD = {
    jobId: 'j1',
    tenantId: 't',
    provider: 'internal',
    providerModelId: 'm',
} as unknown as JobPayload;

// The catalog card carries the FIRST listed type's rate: $36/h.
const CATALOG_PER_SECOND = 36 / 3600;

beforeEach(() => {
    getProviderModel.mockReset();
    fetchSageMakerHostingPrice.mockReset();
    resetHostingPriceCache();
    getProviderModel.mockResolvedValue({
        pricing: { currency: 'USD', perComputeSecond: CATALOG_PER_SECOND },
    });
});

describe('priceJob for a pooled Deployment', () => {
    it('prices compute seconds at the serving type, not the catalog rate', async () => {
        fetchSageMakerHostingPrice.mockResolvedValue({ usd: 72, unit: 'Hrs' });
        const cost = await priceJob(
            PAYLOAD,
            { computeSeconds: 100 },
            {
                expected: ['computeSeconds'],
                instance: { instanceType: 'ml.p4de.24xlarge', region: 'us-east-1' },
            },
        );
        expect(fetchSageMakerHostingPrice).toHaveBeenCalledWith('us-east-1', 'ml.p4de.24xlarge');
        expect(cost.totalCost).toBeCloseTo((72 / 3600) * 100, 6);
    });

    it('keeps the catalog rate when the list price is unavailable', async () => {
        fetchSageMakerHostingPrice.mockResolvedValue(null);
        const cost = await priceJob(
            PAYLOAD,
            { computeSeconds: 100 },
            { expected: ['computeSeconds'], instance: { instanceType: 'ml.x', region: 'us-east-1' } },
        );
        expect(cost.totalCost).toBeCloseTo(CATALOG_PER_SECOND * 100, 6);
    });

    it('never looks up a price without a serving instance', async () => {
        const cost = await priceJob(PAYLOAD, { computeSeconds: 100 }, { expected: ['computeSeconds'] });
        expect(fetchSageMakerHostingPrice).not.toHaveBeenCalled();
        expect(cost.totalCost).toBeCloseTo(CATALOG_PER_SECOND * 100, 6);
    });

    it('caches the list price across jobs', async () => {
        fetchSageMakerHostingPrice.mockResolvedValue({ usd: 72, unit: 'Hrs' });
        const options = {
            expected: ['computeSeconds' as const],
            instance: { instanceType: 'ml.p4de.24xlarge', region: 'us-east-1' },
        };
        await priceJob(PAYLOAD, { computeSeconds: 1 }, options);
        await priceJob(PAYLOAD, { computeSeconds: 1 }, options);
        expect(fetchSageMakerHostingPrice).toHaveBeenCalledTimes(1);
    });
});
