/**
 * Tests for how `applyProviderPricing` wires repository-seeded prices into pricing
 * resolution.
 *
 * This path had no coverage: the catalog-updater suite mocks `sync-pricing` wholesale,
 * so nothing exercised the order of read, hydrate and merge. It decides whether the
 * thirteen seeded Stability models are priced at all, and it changed after the last
 * end-to-end run, so a unit test is the only evidence standing behind it.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';

const listPriceOverrides = vi.fn();
const listPriceSeeds = vi.fn();
const hydratePriceSeeds = vi.fn();
const updateProviderModelPricing = vi.fn();
const putPriceHistory = vi.fn();
const putInfraRate = vi.fn();
const fetchBedrockPriceList = vi.fn();

vi.mock('../../../infra/catalog-repository.js', () => ({
    listPriceOverrides: (...a: unknown[]) => listPriceOverrides(...a),
    listPriceSeeds: (...a: unknown[]) => listPriceSeeds(...a),
    hydratePriceSeeds: (...a: unknown[]) => hydratePriceSeeds(...a),
    updateProviderModelPricing: (...a: unknown[]) => updateProviderModelPricing(...a),
    putPriceHistory: (...a: unknown[]) => putPriceHistory(...a),
    putInfraRate: (...a: unknown[]) => putInfraRate(...a),
}));
vi.mock('../../../infra/pricing-gateway.js', () => ({
    fetchBedrockPriceList: (...a: unknown[]) => fetchBedrockPriceList(...a),
}));
vi.mock('../../../infra/agentcore-pricing.js', () => ({ fetchAgentCoreRates: vi.fn() }));
vi.mock('../../../infra/fal-pricing.js', () => ({ fetchFalRates: vi.fn() }));
vi.mock('../../../infra/fireworks-pricing.js', () => ({ extractFireworksRates: vi.fn() }));

const { applyProviderPricing } = await import('../../../workers/catalog-sync/sync-pricing.js');

const SEEDED_MODEL = 'stability.stable-image-remove-background-v1:0';

function provider() {
    // `fetchRatesFor` switches on provider.TYPE, not providerId — omitting it sends
    // every provider down the no-rate-API default and would make this suite pass for
    // the wrong reason.
    return { tenantId: 't1', providerId: 'bedrock', type: 'bedrock', status: 'active' } as never;
}
function model(providerModelId: string) {
    return {
        providerModelId,
        modelId: `bedrock/${providerModelId}`,
        providerId: 'bedrock',
        region: 'us-east-1',
        status: 'active',
        outputModalities: ['image'],
        inputModalities: ['image'],
    } as never;
}

beforeEach(() => {
    vi.clearAllMocks();
    listPriceOverrides.mockResolvedValue([]);
    listPriceSeeds.mockResolvedValue([]);
    hydratePriceSeeds.mockResolvedValue({ written: 0, unchanged: 0 });
    fetchBedrockPriceList.mockResolvedValue({});
    updateProviderModelPricing.mockResolvedValue(undefined);
    putPriceHistory.mockResolvedValue(undefined);
});

describe('seed wiring in applyProviderPricing', () => {
    it('prices a seeded model the provider API does not price', async () => {
        const result = await applyProviderPricing(
            provider(),
            'us-east-1',
            [],
            [model(SEEDED_MODEL)],
        );
        expect(result.unpriced).toBe(0);
        expect(updateProviderModelPricing).toHaveBeenCalledTimes(1);
        const written = updateProviderModelPricing.mock.calls[0];
        // The published per-generation price for Remove Background.
        expect(JSON.stringify(written)).toContain('repository-seed');
        expect(JSON.stringify(written)).toContain('0.07');
    });

    it('hydrates only the seeds for models this sync discovered', async () => {
        await applyProviderPricing(provider(), 'us-east-1', [], [model(SEEDED_MODEL)]);
        const [, seeds] = hydratePriceSeeds.mock.calls[0];
        expect(Array.isArray(seeds)).toBe(true);
        // Three regions for exactly the one discovered model, and nothing else.
        expect(new Set((seeds as { providerModelId: string }[]).map((s) => s.providerModelId)))
            .toEqual(new Set([SEEDED_MODEL]));
    });

    it('writes no seed rows for a provider whose models none of the seeds cover', async () => {
        await applyProviderPricing(provider(), 'us-east-1', [], [model('amazon.nova-lite-v1:0')]);
        const [, seeds] = hydratePriceSeeds.mock.calls[0];
        expect(seeds).toHaveLength(0);
    });

    it('reads the stored seeds BEFORE hydrating, so no write-then-read race exists', async () => {
        const order: string[] = [];
        listPriceSeeds.mockImplementation(async () => {
            order.push('read');
            return [];
        });
        hydratePriceSeeds.mockImplementation(async () => {
            order.push('write');
            return { written: 0, unchanged: 0 };
        });
        await applyProviderPricing(provider(), 'us-east-1', [], [model(SEEDED_MODEL)]);
        expect(order).toEqual(['read', 'write']);
    });

    it('passes the stored rows to hydration so unchanged rows can be skipped', async () => {
        const stored = [{ providerModelId: SEEDED_MODEL, region: 'us-east-1', perImage: 0.07 }];
        listPriceSeeds.mockResolvedValue(stored);
        await applyProviderPricing(provider(), 'us-east-1', [], [model(SEEDED_MODEL)]);
        const [, , existing] = hydratePriceSeeds.mock.calls[0];
        expect(existing).toBe(stored);
    });

    it('lets a provider API rate win over a seed for the same model', async () => {
        // The seed is the LAST resort; a published rate must displace it.
        fetchBedrockPriceList.mockResolvedValue({
            [SEEDED_MODEL]: { rates: { perImage: 0.09 }, source: 'aws-price-list' },
        });
        await applyProviderPricing(provider(), 'us-east-1', [], [model(SEEDED_MODEL)]);
        const written = JSON.stringify(updateProviderModelPricing.mock.calls[0]);
        expect(written).toContain('aws-price-list');
        expect(written).toContain('0.09');
        expect(written).not.toContain('repository-seed');
    });
});
