/**
 * Route selection — orders a routed alias's candidate routes by strategy.
 *
 * Pure functions, NO AWS SDK imports. The resolver hydrates each route's
 * provider model (pricing, latency tier, status) and hands the candidates here;
 * this module only decides the ORDER in which they are tried. Failover over that
 * order — skipping removed models, trying the next — stays in the resolver, so a
 * strategy can never turn "the cheapest model is gone" into a hard failure.
 *
 * Strategies:
 *   - `rule_based`        — descending `conditions.priority` (V1 behaviour).
 *   - `cost_optimized`    — ascending indicative cost from the synced rate card.
 *   - `latency_optimized` — by `metadata.latencyTier`: fast → standard → slow.
 *   - `weighted`          — one route drawn at random in proportion to
 *                           `conditions.weight`, then the rest by priority as
 *                           failover. Used for A/B splits and canaries.
 *
 * Conditions (`maxInputTokensLt`, `tenantIdIn`, …) are applied BEFORE any
 * strategy runs and are the same under every strategy: a strategy chooses among
 * routes that are eligible for this request, it never makes an ineligible one
 * eligible. Ties fall back to priority, then to declaration order, so ordering is
 * total and the same input always produces the same order (except `weighted`,
 * which is deterministic only when given a `random` source).
 */

import type { ModelPricing, RateCard, Route, RoutingStrategy } from './models.js';

/** What the selector needs to know about a hydrated route candidate. */
export interface RouteCandidate {
    route: Route;
    /** Position in `alias.routes`; reported on the resolved model as `routeIndex`. */
    index: number;
    pricing?: ModelPricing;
    latencyTier?: 'fast' | 'standard' | 'slow';
}

/** Every strategy the resolver knows how to order. Kept in one place so the Zod enum reads it. */
export const ROUTING_STRATEGIES: readonly RoutingStrategy[] = [
    'rule_based',
    'cost_optimized',
    'latency_optimized',
    'weighted',
];

const LATENCY_RANK: Record<'fast' | 'standard' | 'slow', number> = {
    fast: 0,
    standard: 1,
    slow: 2,
};

/** Tier assumed when the catalog has no latency information — worst, so known-fast wins. */
const UNKNOWN_LATENCY_RANK = 3;

/**
 * Indicative per-request cost used ONLY to rank routes against each other.
 *
 * Rate cards price different things (tokens, images, audio seconds) and a routed
 * alias is single-capability, so its routes bill the same kind of quantity and a
 * like-for-like comparison is meaningful. The figure is a nominal request — 1k
 * input + 1k output tokens for text, one unit for everything else — not a
 * prediction of this call's bill; the bill is computed after the call from the
 * real usage by `cost-calculator.ts`. Routes with no pricing rank LAST: an
 * unknown price is not a low price, and ranking it first would make "we have
 * not synced a rate yet" the cheapest option.
 */
export function indicativeCost(pricing: ModelPricing | undefined): number | null {
    if (!pricing) return null;
    const card: RateCard = pricing;
    const token = (card.inputPer1kTokens ?? 0) + (card.outputPer1kTokens ?? 0);
    if (token > 0) return token;
    const unit =
        card.perImage ??
        card.perOutput ??
        card.perAudioSecond ??
        card.perVideoSecond ??
        card.perComputeSecond ??
        card.perMegapixel ??
        card.perInferenceStep;
    return unit !== undefined && unit > 0 ? unit : null;
}

const priorityOf = (c: RouteCandidate) => c.route.conditions?.priority ?? 0;

/** Priority desc, then declaration order — the tiebreak every strategy shares. */
function byPriority(a: RouteCandidate, b: RouteCandidate): number {
    return priorityOf(b) - priorityOf(a) || a.index - b.index;
}

function byCost(a: RouteCandidate, b: RouteCandidate): number {
    const ca = indicativeCost(a.pricing);
    const cb = indicativeCost(b.pricing);
    if (ca === null && cb === null) return byPriority(a, b);
    if (ca === null) return 1;
    if (cb === null) return -1;
    return ca - cb || byPriority(a, b);
}

function byLatency(a: RouteCandidate, b: RouteCandidate): number {
    const ra = a.latencyTier ? LATENCY_RANK[a.latencyTier] : UNKNOWN_LATENCY_RANK;
    const rb = b.latencyTier ? LATENCY_RANK[b.latencyTier] : UNKNOWN_LATENCY_RANK;
    return ra - rb || byPriority(a, b);
}

/**
 * A `weighted` alias with more than one route must carry a positive weight on
 * at least one route.
 *
 * Alias writes refuse one that does not, so a stored multi-route alias without
 * one is corrupt data rather than a configuration to degrade around. Callers
 * skip this check for a single-route alias, which the writers also exempt.
 *
 * @throws {Error} when no route has `conditions.weight > 0`.
 */
export function assertWeightedRoutes(aliasId: string, routes: readonly Route[]): void {
    if (!routes.some((route) => (route.conditions?.weight ?? 0) > 0)) {
        throw new Error(
            `Weighted alias '${aliasId}' has no route with conditions.weight > 0`,
        );
    }
}

/**
 * Weighted draw: pick one route with probability proportional to its weight,
 * then order the remainder by priority so failover is deterministic.
 *
 * A route with no weight (or weight 0) is never drawn first but remains a
 * failover target — that is how a canary is retired without deleting it. When
 * no CANDIDATE carries a positive weight, every weighted route was ineligible
 * for this request (disabled, filtered out by its conditions, or not in the
 * catalog), and the remaining routes are tried in priority order as failover.
 * A multi-route alias always has one ({@link assertWeightedRoutes}); a
 * single-route alias needs none.
 */
function weightedOrder(candidates: RouteCandidate[], random: () => number): RouteCandidate[] {
    const rest = [...candidates].sort(byPriority);
    const total = candidates.reduce((s, c) => s + Math.max(0, c.route.conditions?.weight ?? 0), 0);
    if (total <= 0) return rest;

    let roll = random() * total;
    let chosen: RouteCandidate | undefined;
    for (const c of candidates) {
        const w = Math.max(0, c.route.conditions?.weight ?? 0);
        if (w <= 0) continue;
        roll -= w;
        if (roll < 0) {
            chosen = c;
            break;
        }
    }
    // Floating-point edge: roll landed exactly on `total`. Take the last weighted route.
    chosen ??= [...candidates].reverse().find((c) => (c.route.conditions?.weight ?? 0) > 0);
    if (!chosen) return rest;
    return [chosen, ...rest.filter((c) => c !== chosen)];
}

export interface OrderOptions {
    /** Random source in [0, 1). Injected so `weighted` is testable; defaults to `Math.random`. */
    random?: () => number;
}

/**
 * Order candidate routes for a strategy. Returns a NEW array; input is untouched.
 *
 * @throws {Error} for a value outside {@link RoutingStrategy}; alias writes accept
 *   only those, so any other value is corrupt data.
 */
export function orderRoutes(
    strategy: RoutingStrategy,
    candidates: readonly RouteCandidate[],
    options: OrderOptions = {},
): RouteCandidate[] {
    const list = [...candidates];
    switch (strategy) {
        case 'rule_based':
            return list.sort(byPriority);
        case 'cost_optimized':
            return list.sort(byCost);
        case 'latency_optimized':
            return list.sort(byLatency);
        case 'weighted':
            return weightedOrder(list, options.random ?? Math.random);
        default: {
            const unknown: never = strategy;
            throw new Error(`Unknown routing strategy '${String(unknown)}'`);
        }
    }
}
