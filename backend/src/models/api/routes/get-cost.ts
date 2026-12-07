/**
 * GET /models/usage/cost — durable historical/monthly spend from cost aggregates.
 *
 * Unlike GET /usage (a rolling ~7-day summary off raw invocation records, which
 * carry a 7-day TTL), this reads the never-expiring monthly aggregates (and
 * bounded-TTL daily aggregates) maintained by the cost-aggregator worker.
 *
 * Query params:
 *   granularity = "month" (default) | "day"
 *   from, to    = inclusive period bounds ("yyyy-MM" or "yyyy-MM-dd"); both or neither
 *
 * Costs are stored as integer pico-dollars and returned as exact decimal strings.
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import {
    listCostAggregates,
    picosToUsdString,
    usdStringToPicos,
    type CostAggregate,
    type CostGranularity,
} from '../../infra/cost-repository.js';
import { sumUsage } from '../../domain/cost-units.js';
import type { UsageQuantities } from '../../domain/models.js';

/**
 * Buckets accumulate money as `bigint` PICO-dollars, never as a JS number.
 *
 * Summing `number` USD values compounds binary-float error across every
 * aggregate in the range, and the totals here are the figures a customer is
 * billed against. Picos are exact integers, so the sum is exact and the response
 * carries a decimal STRING — the same contract the agents cost API uses.
 */
interface Bucket {
    invocationCount: number;
    /**
     * Accumulated quantity per billing unit.
     *
     * A map rather than named token columns: a cost report of media work needs the
     * quantity that explains the charge, and "$12.40 over 3,100 images" is
     * auditable against a bill where "$12.40 over 0 tokens" is the number and none
     * of the reason.
     */
    usage: UsageQuantities;
    /**
     * Invocations whose cost is unknown. They add nothing to `totalCost`, so
     * without this a total that omits them looks complete.
     */
    unpricedCount: number;
    totalCostPicos: bigint;
    currency: string;
}

function emptyBucket(): Bucket {
    return {
        invocationCount: 0,
        usage: {},
        unpricedCount: 0,
        totalCostPicos: 0n,
        currency: 'USD',
    };
}

function add(bucket: Bucket, a: CostAggregate): void {
    bucket.invocationCount += a.invocationCount;
    bucket.usage = sumUsage([bucket.usage, a.usage]);
    bucket.unpricedCount += a.unpricedCount;
    bucket.totalCostPicos += usdStringToPicos(a.totalCost);
    bucket.currency = a.currency || bucket.currency;
}

/** The quantity + completeness fields shared by every row of the response. */
function quantities(b: Bucket) {
    return { usage: b.usage, unpricedCount: b.unpricedCount };
}

export const getCost: RouteHandler = async (event, ctx, _params) => {
    const q = event.queryStringParameters ?? {};
    const granularity = (q.granularity ?? 'month') as CostGranularity;

    if (granularity !== 'month' && granularity !== 'day') {
        return errorResponse(
            422,
            'VALIDATION_ERROR',
            "granularity must be 'month' or 'day'",
        );
    }

    const from = q.from || undefined;
    const to = q.to || undefined;
    if ((from && !to) || (!from && to)) {
        return errorResponse(422, 'VALIDATION_ERROR', 'from and to must be provided together');
    }

    const aggregates = await listCostAggregates(ctx.tenantId, granularity, from, to);

    const summary = emptyBucket();
    const byModelMap = new Map<string, Bucket & { provider: string }>();
    const byPeriodMap = new Map<string, Bucket>();

    for (const a of aggregates) {
        add(summary, a);

        const m = byModelMap.get(a.providerModelId) ?? { ...emptyBucket(), provider: a.provider };
        add(m, a);
        m.provider = a.provider || m.provider;
        byModelMap.set(a.providerModelId, m);

        const p = byPeriodMap.get(a.period) ?? emptyBucket();
        add(p, a);
        byPeriodMap.set(a.period, p);
    }

    const response = {
        granularity,
        from: from ?? null,
        to: to ?? null,
        summary: {
            invocationCount: summary.invocationCount,
            ...quantities(summary),
            totalCost: picosToUsdString(summary.totalCostPicos),
            currency: summary.currency,
        },
        byModel: [...byModelMap.entries()]
            // Sort on the exact integer, then stringify. Sorting the formatted
            // strings would order them lexicographically — putting "9" above
            // "10" — and subtracting them is not arithmetic at all.
            // Three-way, with a deterministic tiebreak. Returning -1 for both
            // argument orders on equal spend is an inconsistent comparator, and
            // Array.sort is free to order those rows differently between runs —
            // a report that reshuffles on refresh looks like the data changed.
            .sort(
                (a, b) =>
                    (b[1].totalCostPicos > a[1].totalCostPicos
                        ? 1
                        : b[1].totalCostPicos < a[1].totalCostPicos
                          ? -1
                          : 0) || a[0].localeCompare(b[0]),
            )
            .map(([providerModelId, b]) => ({
                providerModelId,
                provider: b.provider,
                invocationCount: b.invocationCount,
                ...quantities(b),
                totalCost: picosToUsdString(b.totalCostPicos),
                currency: b.currency,
            })),
        byPeriod: [...byPeriodMap.entries()]
            .map(([period, b]) => ({
                period,
                invocationCount: b.invocationCount,
                ...quantities(b),
                totalCost: picosToUsdString(b.totalCostPicos),
                currency: b.currency,
            }))
            .sort((a, b) => (a.period < b.period ? 1 : -1)),
    };

    return jsonResponse(response);
};
