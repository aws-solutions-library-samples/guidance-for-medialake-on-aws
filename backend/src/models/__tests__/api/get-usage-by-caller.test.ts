/**
 * GET /models/usage — the by-caller breakdown.
 *
 * `sourceService` was persisted on every invocation and never read back, so
 * caller attribution was write-only: the platform recorded who drove the spend
 * and had no way to answer the question. These tests cover the arithmetic that
 * makes the answer trustworthy — chiefly that the rows still sum to the total.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { picosToUsdString, usdStringToPicos } from '../../infra/cost-repository.js';

const mockListRecentInvocations = vi.fn();
vi.mock('../../infra/invocation-repository.js', () => ({
    listRecentInvocations: (...args: unknown[]) => mockListRecentInvocations(...args),
}));

vi.mock('@medialake/utilities', () => ({
    jsonResponse: (body: unknown) => ({ statusCode: 200, body }),
}));

const { getUsage } = await import('../../api/routes/get-usage.js');

interface RecordOverrides {
    sourceService?: string;
    totalCost?: number | null;
    inputTokens?: number;
    outputTokens?: number;
    logicalModelId?: string;
}

function invocation(overrides: RecordOverrides = {}) {
    return {
        logicalModelId: overrides.logicalModelId ?? 'claude',
        provider: 'bedrock',
        sourceService: overrides.sourceService,
        usage: {
            inputTokens: overrides.inputTokens ?? 100,
            outputTokens: overrides.outputTokens ?? 10,
        },
        cost: {
            totalCost: overrides.totalCost === undefined ? 0.01 : overrides.totalCost,
        },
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

describe('GET /models/usage byCaller', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('groups spend by the calling service', async () => {
        const body = await usageFor([
            invocation({ sourceService: 'agents-runtime', totalCost: 0.03 }),
            invocation({ sourceService: 'agents-runtime', totalCost: 0.02 }),
            invocation({ sourceService: 'pipelines-node', totalCost: 0.01 }),
        ]);

        const byService = Object.fromEntries(
            body.byCaller.map((c: any) => [c.sourceService, c]),
        );
        expect(byService['agents-runtime'].invocationCount).toBe(2);
        expect(byService['agents-runtime'].totalCost).toBeCloseTo(0.05);
        expect(byService['pipelines-node'].invocationCount).toBe(1);
    });

    it('puts calls with no source service in an explicit unattributed bucket', async () => {
        // Dropping them would make the rows fail to sum to the total, so the view
        // would under-report while looking complete.
        const body = await usageFor([
            invocation({ sourceService: 'agents-runtime', totalCost: 0.03 }),
            invocation({ sourceService: undefined, totalCost: 0.07 }),
        ]);

        const unattributed = body.byCaller.find((c: any) => c.sourceService === 'unattributed');
        expect(unattributed.totalCost).toBeCloseTo(0.07);
    });

    it('treats a blank source service as unattributed, not as its own caller', async () => {
        // A header present but empty is nobody claiming a caller, and an empty
        // string would otherwise render as a nameless row.
        const body = await usageFor([invocation({ sourceService: '   ', totalCost: 0.02 })]);

        expect(body.byCaller).toHaveLength(1);
        expect(body.byCaller[0].sourceService).toBe('unattributed');
    });

    it('the caller rows sum EXACTLY to the reported total', async () => {
        // The invariant that makes the breakdown trustworthy. If it ever fails,
        // one of the numbers on screen is a lie.
        //
        // Asserted exactly rather than with toBeCloseTo, which is what the move
        // to integer picos buys: 0.03 + 0.02 + 0.05 as JS floats is
        // 0.09999999999999999, so a float implementation could only ever be
        // "close". Summing the response strings is also deliberately avoided —
        // that is string concatenation, and it is how the earlier version of this
        // test passed while comparing '00.050.030.02' to '0.1'.
        const body = await usageFor([
            invocation({ sourceService: 'agents-runtime', totalCost: 0.03 }),
            invocation({ sourceService: 'pipelines-node', totalCost: 0.02 }),
            invocation({ sourceService: undefined, totalCost: 0.05 }),
        ]);

        const summed = body.byCaller.reduce(
            (acc: bigint, c: { totalCost: string | null }) => acc + usdStringToPicos(c.totalCost),
            0n,
        );
        expect(picosToUsdString(summed)).toBe(body.summary.totalCost);
        expect(body.summary.totalCost).toBe('0.1');
    });

    it('keeps an unpriced caller as null rather than reporting zero spend', async () => {
        // Zero would claim the caller was free. Null says the price is unknown.
        const body = await usageFor([invocation({ sourceService: 'agents-runtime', totalCost: null })]);

        expect(body.byCaller[0].totalCost).toBeNull();
        expect(body.byCaller[0].invocationCount).toBe(1);
    });

    it('still counts tokens for an unpriced caller', async () => {
        // Consumption happened even where the price is unknown, and hiding it
        // makes real usage invisible.
        const body = await usageFor([
            invocation({ sourceService: 'agents-runtime', totalCost: null, inputTokens: 500 }),
        ]);

        expect(body.byCaller[0].usage.inputTokens).toBe(500);
    });

    it('orders callers by spend so the biggest is first', async () => {
        const body = await usageFor([
            invocation({ sourceService: 'small', totalCost: 0.01 }),
            invocation({ sourceService: 'big', totalCost: 0.5 }),
            invocation({ sourceService: 'middle', totalCost: 0.1 }),
        ]);

        expect(body.byCaller.map((c: any) => c.sourceService)).toEqual(['big', 'middle', 'small']);
    });

    it('orders by call count when nothing is priced', async () => {
        // Otherwise the list order is arbitrary in exactly the case where the
        // reader has nothing else to go on.
        const body = await usageFor([
            invocation({ sourceService: 'quiet', totalCost: null }),
            invocation({ sourceService: 'busy', totalCost: null }),
            invocation({ sourceService: 'busy', totalCost: null }),
        ]);

        expect(body.byCaller.map((c: any) => c.sourceService)).toEqual(['busy', 'quiet']);
    });

    it('returns an empty breakdown rather than failing when there is no usage', async () => {
        const body = await usageFor([]);
        expect(body.byCaller).toEqual([]);
        expect(body.summary.invocationCount).toBe(0);
    });

    it('does not group by any caller_context field', async () => {
        // Choosing which callerContext id identifies "the thing that cost money"
        // would be interpreting another domain's ids, which this domain does not
        // do. Per-entity attribution belongs to the owning domain.
        const body = await usageFor([
            { ...invocation({ sourceService: 'agents-runtime' }), callerContext: { agentId: 'a1' } },
            { ...invocation({ sourceService: 'agents-runtime' }), callerContext: { agentId: 'a2' } },
        ]);

        expect(body.byCaller).toHaveLength(1);
        expect(JSON.stringify(body.byCaller)).not.toContain('a1');
    });
});


describe('GET /models/usage byModel ordering', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('orders models by spend descending, so the costliest is first for any consumer', async () => {
        const body = await usageFor([
            invocation({ logicalModelId: 'cheap', totalCost: 0.001 }),
            invocation({ logicalModelId: 'expensive', totalCost: 0.5 }),
            invocation({ logicalModelId: 'middling', totalCost: 0.05 }),
        ]);

        expect(body.byModel.map((m: any) => m.modelId)).toEqual([
            'expensive',
            'middling',
            'cheap',
        ]);
    });

    it('compares spend numerically, not as formatted text', async () => {
        const body = await usageFor([
            invocation({ logicalModelId: 'nine', totalCost: 9 }),
            invocation({ logicalModelId: 'ten', totalCost: 10 }),
        ]);

        // Lexicographic ordering of the formatted decimals would rank "9" above
        // "10" and put the cheaper model first.
        expect(body.byModel[0].modelId).toBe('ten');
    });

    it('falls back to call count, then model id, so an all-unpriced list is still stable', async () => {
        const body = await usageFor([
            invocation({ logicalModelId: 'b-model', totalCost: null }),
            invocation({ logicalModelId: 'a-model', totalCost: null }),
            invocation({ logicalModelId: 'a-model', totalCost: null }),
        ]);

        // a-model has two calls so it leads; ties would then break on id.
        expect(body.byModel.map((m: any) => m.modelId)).toEqual(['a-model', 'b-model']);
        expect(body.byModel[0].totalCost).toBeNull();
    });
});


/**
 * These records are a bare cast over DynamoDB items, so the aggregate has to cope
 * with a row that predates a field. `totalCost !== null` said an ABSENT cost was
 * priced, which counted the call as priced with a zero amount — reporting
 * unpriced usage as free, the one failure mode nothing downstream can see.
 */
describe('an absent cost is unpriced, not free', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it.each([
        ['absent', undefined],
        ['NaN', Number.NaN],
    ])('counts a %s cost as unpriced', async (_label, totalCost) => {
        const body = await usageFor([
            { ...invocation(), cost: { totalCost } },
            invocation({ totalCost: 0.01 }),
        ]);

        expect(body.summary.unpricedCount).toBe(1);
        // The one real rate, not two — and certainly not a zero blended in.
        expect(body.summary.totalCost).toBe('0.01');
    });

    it('an all-absent list reports no pricing rather than a total of zero', async () => {
        const body = await usageFor([{ ...invocation(), cost: { totalCost: undefined } }]);

        expect(body.summary.totalCost).toBeNull();
        expect(body.summary.unpricedCount).toBe(1);
    });

    it('the caller and model rows agree with the summary', async () => {
        const body = await usageFor([
            { ...invocation({ sourceService: 'agents-runtime' }), cost: { totalCost: undefined } },
            invocation({ sourceService: 'agents-runtime', totalCost: 0.02 }),
        ]);

        expect(body.byCaller[0].unpricedCount).toBe(1);
        expect(body.byCaller[0].totalCost).toBe('0.02');
        expect(body.byModel[0].unpricedCount).toBe(1);
        expect(body.byModel[0].totalCost).toBe('0.02');
    });
});
