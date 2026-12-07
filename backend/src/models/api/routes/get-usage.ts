/**
 * GET /models/usage — aggregate usage summary from invocation records.
 *
 * Queries recent invocations and aggregates by model, by caller, and totals.
 *
 * WHY A BY-CALLER BREAKDOWN LIVES HERE
 * ------------------------------------
 * The Models domain owns model spend, and the question "how much of my model
 * spend came from the agents runtime versus a pipeline node versus a direct
 * call" is a question about model spend. `sourceService` is already persisted on
 * every invocation for exactly this; until now nothing read it back, so the
 * attribution was write-only.
 *
 * It groups by `sourceService` and NOTHING ELSE. Choosing which field of
 * `callerContext` identifies "the thing that cost money" would be interpreting
 * another domain's ids, which this domain deliberately does not do — per-entity
 * attribution belongs to the domain that owns the entity, and the agents domain
 * already serves it at `GET /agents/{id}/cost`.
 *
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse } from '@medialake/utilities';
import { listRecentInvocations } from '../../infra/invocation-repository.js';
import { picosToUsdString, usdToPicos } from '../../infra/cost-repository.js';
import { sumUsage } from '../../domain/cost-units.js';
import type { UsageQuantities } from '../../domain/models.js';

/**
 * Bucket for invocations that carried no `sourceService`.
 *
 * An explicit bucket, never dropped: if unattributed spend vanished from this
 * breakdown, the rows would not sum to `summary.totalCost` and the caller view
 * would under-report while looking complete. "Unattributed" is also the honest
 * word — `sourceService` is a request header, so its absence means nobody
 * claimed a caller, not that the call came from a human.
 */
const UNATTRIBUTED = 'unattributed';

interface CallerBucket {
    sourceService: string;
    invocationCount: number;
    usage: UsageQuantities;
    /** Exact integer pico-dollars; stringified only in the response. */
    totalCostPicos: bigint;
    hasPricing: boolean;
    /** Invocations whose cost could not be resolved. Never summed as zero. */
    unpricedCount: number;
}

export const getUsage: RouteHandler = async (_event, ctx, _params) => {
    const records = await listRecentInvocations(ctx.tenantId, 1000);

    // Aggregate usage across all invocations
    let totalUsage: UsageQuantities = {};
    // Picos, not a float: summing USD numbers across up to 1000 invocations
    // compounds binary-float error into the figure a customer is billed against.
    let totalCostPicos = 0n;
    let invocationCount = 0;
    let hasPricing = false;
    // Counted, and reported alongside the total rather than folded into it.
    // `totalCost` alone cannot express a partial answer: it is null only when
    // NOTHING priced, so a run where 3 of 5 invocations priced reported the sum of
    // 3 as though it were the sum of 5 — understating spend with no indication
    // that anything was missing. This is the same accounting the agent cost API
    // already does with `unpricedCount`.
    let unpricedCount = 0;
    // Which rate source produced the spend, so a figure is auditable rather than
    // merely displayed. `curated` means an operator-maintained override was
    // applied instead of the published AWS rate — worth seeing, because that is
    // exactly where a stale or wrong rate hides.
    const pricingSources: Record<string, number> = {};

    const byModel: Record<string, {
        modelId: string;
        aliasId: string | null;
        provider: string;
        providerModelId: string;
        invocationCount: number;
        usage: UsageQuantities;
        totalCostPicos: bigint;
        hasPricing: boolean;
        unpricedCount: number;
    }> = {};

    const byCaller: Record<string, CallerBucket> = {};

    for (const record of records) {
        invocationCount++;
        totalUsage = sumUsage([totalUsage, record.usage ?? {}]);

        // Priced means a real finite number and nothing else. These records are a
        // bare cast over DynamoDB items, so a `!== null` test would count an
        // `undefined` or a NaN as priced with a zero amount, reporting unpriced
        // usage as free.
        const priced = typeof record.cost.totalCost === 'number' && Number.isFinite(record.cost.totalCost);
        if (priced) {
            totalCostPicos += usdToPicos(record.cost.totalCost as number);
            hasPricing = true;
            const source = record.cost.pricingSource ?? 'unknown';
            pricingSources[source] = (pricingSources[source] ?? 0) + 1;
        } else {
            unpricedCount++;
        }

        // Grouped on the RESOLVED identity, not the reference alone.
        //
        // Keying on `logicalModelId` merged rows that are not the same model: an
        // alias re-pointed at a different target, or a rule_based alias that fans
        // out across several, reported one row whose cost was the sum of two
        // different models from possibly two different providers. Observed live —
        // `background-removal` covered both
        // `stability.stable-image-remove-background-v1:0` on bedrock and
        // `fal-ai/imageutils/rembg` on fal, and the table showed a single line.
        //
        // The provider is part of the key too: the same providerModelId can be
        // served by more than one provider, and their rates differ.
        const key = `${record.logicalModelId}\u0000${record.provider}\u0000${record.providerModelId}`;
        if (!byModel[key]) {
            byModel[key] = {
                modelId: record.logicalModelId,
                // Which alias the caller named, when they named one. Null for a
                // direct provider-model reference — distinct from "the alias is
                // called the same thing as the model".
                aliasId: record.aliasId ?? null,
                provider: record.provider,
                providerModelId: record.providerModelId,
                invocationCount: 0,
                usage: {},
                totalCostPicos: 0n,
                hasPricing: false,
                unpricedCount: 0,
            };
        }

        const modelEntry = byModel[key];
        modelEntry.invocationCount++;
        modelEntry.usage = sumUsage([modelEntry.usage, record.usage ?? {}]);

        if (priced) {
            modelEntry.totalCostPicos += usdToPicos(record.cost.totalCost as number);
            modelEntry.hasPricing = true;
        } else {
            modelEntry.unpricedCount++;
        }

        const callerKey = record.sourceService?.trim() || UNATTRIBUTED;
        if (!byCaller[callerKey]) {
            byCaller[callerKey] = {
                sourceService: callerKey,
                invocationCount: 0,
                usage: {},
                totalCostPicos: 0n,
                hasPricing: false,
                unpricedCount: 0,
            };
        }
        const callerEntry = byCaller[callerKey];
        callerEntry.invocationCount++;
        callerEntry.usage = sumUsage([callerEntry.usage, record.usage ?? {}]);
        if (priced) {
            callerEntry.totalCostPicos += usdToPicos(record.cost.totalCost as number);
            callerEntry.hasPricing = true;
        } else {
            callerEntry.unpricedCount++;
        }
    }

    const response = {
        summary: {
            invocationCount,
            usage: totalUsage,
            totalCost: hasPricing ? picosToUsdString(totalCostPicos) : null,
            currency: 'USD',
            unpricedCount,
            // A LIST, not an object keyed by source: the response serializer
            // camel-cases object KEYS, which would rewrite "aws-price-list" and
            // leave a consumer unable to map the answer back to the source name.
            pricingSources: Object.entries(pricingSources)
                .map(([source, invocations]) => ({ source, invocations }))
                .sort((a, b) => b.invocations - a.invocations || a.source.localeCompare(b.source)),
        },
        // Descending by spend, matching byCaller below, so the costliest model is
        // first for any consumer rather than only in a UI that happens to sort.
        // Compared as integer picos BEFORE stringifying: comparing the formatted
        // decimals lexicographically would rank "9" above "10".
        byModel: Object.values(byModel)
            .sort(
                (a, b) =>
                    (b.totalCostPicos > a.totalCostPicos
                        ? 1
                        : b.totalCostPicos < a.totalCostPicos
                          ? -1
                          : 0) ||
                    b.invocationCount - a.invocationCount ||
                    a.modelId.localeCompare(b.modelId) ||
                    // Tie-break on the resolved target so two rows sharing an alias
                    // have a deterministic order rather than insertion order.
                    a.providerModelId.localeCompare(b.providerModelId),
            )
            .map((m) => ({
                modelId: m.modelId,
                aliasId: m.aliasId,
                provider: m.provider,
                providerModelId: m.providerModelId,
                invocationCount: m.invocationCount,
                usage: m.usage,
                totalCost: m.hasPricing ? picosToUsdString(m.totalCostPicos) : null,
                currency: 'USD',
                unpricedCount: m.unpricedCount,
            })),
        // Descending by spend, then by call count for the unpriced case, so the
        // biggest caller is first and the list is stable when everything is null.
        byCaller: Object.values(byCaller)
            // Sort on the exact integer BEFORE stringifying: subtracting the
            // formatted strings is not arithmetic, and comparing them
            // lexicographically would rank "9" above "10".
            .sort(
                (a, b) =>
                    (b.totalCostPicos > a.totalCostPicos
                        ? 1
                        : b.totalCostPicos < a.totalCostPicos
                          ? -1
                          : 0) ||
                    b.invocationCount - a.invocationCount ||
                    a.sourceService.localeCompare(b.sourceService),
            )
            .map((c) => ({
                sourceService: c.sourceService,
                invocationCount: c.invocationCount,
                usage: c.usage,
                totalCost: c.hasPricing ? picosToUsdString(c.totalCostPicos) : null,
                currency: 'USD',
                unpricedCount: c.unpricedCount,
            })),
    };

    return jsonResponse(response);
};
