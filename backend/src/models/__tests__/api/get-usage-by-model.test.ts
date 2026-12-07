/**
 * GET /models/usage — the by-model breakdown groups on the RESOLVED identity.
 *
 * Keying on `logicalModelId` alone merged rows that are not the same model. Seen
 * live in a test deployment: the `background-removal` alias was re-pointed from
 * `stability.stable-image-remove-background-v1:0` on bedrock to
 * `fal-ai/imageutils/rembg` on fal, and the usage table reported ONE row whose
 * invocation count and cost summed two different models from two different
 * providers — with no way to tell from the UI which model the spend belonged to.
 * A rule_based alias that fans out across several targets has the same problem
 * without anyone re-pointing anything.
 *
 * These tests pin the split, and pin that the split does not change the totals:
 * the rows must still sum to what the summary says.
 */

import { describe, it, expect, vi } from 'vitest';

const mockListRecentInvocations = vi.fn();
vi.mock('../../infra/invocation-repository.js', () => ({
    listRecentInvocations: (...args: unknown[]) => mockListRecentInvocations(...args),
}));

vi.mock('@medialake/utilities', () => ({
    jsonResponse: (body: unknown) => ({ statusCode: 200, body }),
}));

const { getUsage } = await import('../../api/routes/get-usage.js');

interface Overrides {
    logicalModelId?: string;
    aliasId?: string | null;
    provider?: string;
    providerModelId?: string;
    totalCost?: number | null;
    images?: number;
}

function invocation(o: Overrides = {}) {
    return {
        logicalModelId: o.logicalModelId ?? 'background-removal',
        aliasId: o.aliasId === undefined ? (o.logicalModelId ?? 'background-removal') : o.aliasId,
        provider: o.provider ?? 'fal',
        providerModelId: o.providerModelId ?? 'fal-ai/imageutils/rembg',
        usage: { images: o.images ?? 1 },
        cost: { totalCost: o.totalCost === undefined ? 0.01 : o.totalCost },
    };
}

async function usageFor(records: unknown[]) {
    mockListRecentInvocations.mockResolvedValue(records);
    const response = (await getUsage(
        {} as never,
        { tenantId: 't-1' } as never,
        {} as never,
    )) as unknown as { body: Record<string, any> };
    return response.body;
}

describe('byModel grouping — one alias, two resolved models', () => {
    it('splits a re-pointed alias into one row per resolved model', async () => {
        const body = await usageFor([
            invocation({
                provider: 'bedrock',
                providerModelId: 'stability.stable-image-remove-background-v1:0',
                totalCost: 0.04,
            }),
            invocation({
                provider: 'bedrock',
                providerModelId: 'stability.stable-image-remove-background-v1:0',
                totalCost: 0.04,
            }),
            invocation({ provider: 'fal', providerModelId: 'fal-ai/imageutils/rembg', totalCost: 0.01 }),
        ]);

        const rows = body.byModel;
        expect(rows).toHaveLength(2);

        const bedrock = rows.find((r: any) => r.provider === 'bedrock');
        const fal = rows.find((r: any) => r.provider === 'fal');

        // Same alias on both rows — that is the point: the alias is preserved AND
        // the target it resolved to is now visible beside it.
        expect(bedrock.modelId).toBe('background-removal');
        expect(fal.modelId).toBe('background-removal');
        expect(bedrock.providerModelId).toBe('stability.stable-image-remove-background-v1:0');
        expect(fal.providerModelId).toBe('fal-ai/imageutils/rembg');
        expect(bedrock.invocationCount).toBe(2);
        expect(fal.invocationCount).toBe(1);
    });

    it('keeps the same providerModelId apart when two providers serve it', async () => {
        const body = await usageFor([
            invocation({ provider: 'fal', providerModelId: 'shared/model' }),
            invocation({ provider: 'fireworks', providerModelId: 'shared/model' }),
        ]);
        expect(body.byModel).toHaveLength(2);
    });

    it('still collapses genuinely identical invocations', async () => {
        const body = await usageFor([invocation(), invocation(), invocation()]);
        expect(body.byModel).toHaveLength(1);
        expect(body.byModel[0].invocationCount).toBe(3);
    });

    it('reports aliasId as null for a direct provider-model reference', async () => {
        const body = await usageFor([
            invocation({ logicalModelId: 'fal/fal-ai/flux/schnell', aliasId: null }),
        ]);
        expect(body.byModel[0].aliasId).toBeNull();
    });

    it('does not change the totals when it splits a row', async () => {
        const records = [
            invocation({ provider: 'bedrock', providerModelId: 'a', totalCost: 0.04 }),
            invocation({ provider: 'fal', providerModelId: 'b', totalCost: 0.01 }),
        ];
        const body = await usageFor(records);

        expect(body.summary.invocationCount).toBe(2);
        const rowSum = body.byModel.reduce(
            (acc: number, r: any) => acc + Number(r.totalCost ?? 0),
            0,
        );
        expect(rowSum).toBeCloseTo(Number(body.summary.totalCost), 9);
        expect(
            body.byModel.reduce((acc: number, r: any) => acc + r.invocationCount, 0),
        ).toBe(body.summary.invocationCount);
    });

    it('keeps unpriced rows attributable rather than folding them together', async () => {
        const body = await usageFor([
            invocation({ provider: 'fal', providerModelId: 'x', totalCost: null }),
            invocation({ provider: 'bedrock', providerModelId: 'y', totalCost: null }),
        ]);
        expect(body.byModel).toHaveLength(2);
        expect(body.byModel.every((r: any) => r.totalCost === null)).toBe(true);
        expect(body.byModel.every((r: any) => r.unpricedCount === 1)).toBe(true);
    });

    it('separates rows whose ids would collide under naive concatenation', async () => {
        // fal endpoint ids contain slashes, so a "/"-joined key could make two
        // distinct pairs hash to the same string.
        const body = await usageFor([
            invocation({ logicalModelId: 'a/b', provider: 'fal', providerModelId: 'c' }),
            invocation({ logicalModelId: 'a', provider: 'fal', providerModelId: 'b/c' }),
        ]);
        expect(body.byModel).toHaveLength(2);
    });
});
