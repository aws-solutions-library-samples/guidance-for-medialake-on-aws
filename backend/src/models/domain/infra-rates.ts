/**
 * AgentCore infrastructure rates — resolution only. Pure functions, NO rate
 * literals, NO seed file, NO AWS SDK imports.
 *
 * WHY THESE LIVE IN THE MODELS DOMAIN
 * -----------------------------------
 * Every domain prices its own facts, but only ONE place may own rates, or the
 * duplication this whole design removes comes straight back. Models already owns the
 * AWS Price List gateway, so it owns rates — including the infrastructure ones that
 * agents and pipelines consume, served over the same endpoint.
 *
 * WHY THEY ARE FETCHED AND NOT SEEDED
 * -----------------------------------
 * They used to be a shipped JSON file, with a docstring promising that extending the
 * gateway would "swap the source without touching a consumer". That has now happened:
 * `infra/agentcore-pricing.ts` reads them from the Price List service code
 * `AmazonBedrockAgentCore`, catalog sync persists them, and this module resolves what
 * was persisted.
 *
 * The swap mattered even though the seeded numbers were CORRECT when checked against
 * the live Price List — all eight of them. That is precisely the danger of a shipped
 * rate: it was right by recency, nothing in the system could detect it becoming
 * wrong, and the failure is silent. Agents would keep pricing facts at a number AWS
 * no longer charges, and the cost reconciler would report drift nobody could explain.
 *
 * Region handling is unchanged: `*` is the fallback and a concrete region shadows it,
 * so a region whose rates differ is corrected with one row rather than a full
 * duplicate table.
 */

/** Wildcard region — a rate that applies wherever no regional row exists. */
export const ANY_REGION = '*';

/**
 * A rate for one dimension in one region over one effective window.
 *
 * `values` carries the components in the snake_case shape the CostFact consumer
 * expects (`per_vcpu_hour` / `per_gb_hour` for compute, `per_1k` for counted units).
 * Values are STRINGS so a decimal never passes through a float.
 */
export interface InfraRateRow {
    dimension: string;
    region: string;
    values: Record<string, string>;
    currency?: string;
    rateVersion: string;
    effectiveFrom: string;
    effectiveTo?: string;
}

export interface ResolvedInfraRate {
    values: Record<string, string>;
    currency?: string;
    rateVersion: string;
    effectiveFrom: string;
}

/**
 * Pick the rate applying to a dimension in a region at a point in time.
 *
 * Specificity beats recency — a regional row exists precisely to override the global
 * one, so a later global refresh must not silently undo it. Among equally specific
 * rows the latest already-started window wins, which is what lets a future-dated rate
 * activate itself.
 *
 * Returns null when nothing applies, which the caller reports as no published rate.
 * That is now a reachable state in a way it was not with a seed file: before the
 * first successful fetch there are no rows, and a consumer records its consumption
 * as PRICING_UNAVAILABLE rather than at a stale number.
 */
export function resolveInfraRate(
    rows: readonly InfraRateRow[],
    dimension: string,
    region: string,
    at: string = new Date().toISOString(),
): ResolvedInfraRate | null {
    const applicable = rows.filter(
        (r) =>
            r.dimension === dimension &&
            (r.region === region || r.region === ANY_REGION) &&
            r.effectiveFrom <= at &&
            (r.effectiveTo === undefined || at < r.effectiveTo),
    );
    if (applicable.length === 0) return null;

    applicable.sort((a, b) => {
        if (a.region !== b.region) return a.region === ANY_REGION ? 1 : -1;
        return a.effectiveFrom < b.effectiveFrom ? 1 : -1;
    });
    const chosen = applicable[0];
    return {
        values: chosen.values,
        currency: chosen.currency,
        rateVersion: chosen.rateVersion,
        effectiveFrom: chosen.effectiveFrom,
    };
}

/**
 * Dimensions this service can serve infrastructure rates for.
 *
 * A fixed list rather than "whatever was fetched": it is the request-validation
 * vocabulary, so a caller asking for a dimension nobody has fetched yet gets an
 * empty rate list ("not published") instead of "unknown dimension" — those are
 * different answers, and only the first is true.
 *
 * Mirrors the AgentCore members of `shared_utilities.cost.CostDimension`, and each
 * entry has a matching row in `USAGETYPE_TO_RATE` in the gateway.
 */
export const INFRA_RATE_DIMENSIONS: readonly string[] = [
    'agentcore_runtime',
    'agentcore_memory_events',
    'agentcore_memory_retrievals',
    'agentcore_memory_storage',
    'agentcore_memory_storage_custom',
    'gateway_invocations',
    'gateway_search',
    'gateway_tool_indexing',
];
