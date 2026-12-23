/**
 * Unit tests for domain/route-selection.ts — strategy ordering for routed aliases.
 *
 * The property every test protects: a strategy ORDERS eligible routes, it never
 * drops one. Failover in the resolver depends on the full list coming back.
 */

import { describe, it, expect } from 'vitest';
import {
    assertWeightedRoutes,
    orderRoutes,
    indicativeCost,
    ROUTING_STRATEGIES,
    type RouteCandidate,
} from '../../domain/route-selection.js';
import type { ModelPricing, Route } from '../../domain/models.js';

function route(id: string, conditions?: Partial<NonNullable<Route['conditions']>>): Route {
    // `priority` is required on a stored route; these tests set only the fields they
    // exercise, and the code under test reads each field defensively.
    return {
        target: { providerId: 'bedrock', providerModelId: id },
        conditions: conditions as Route['conditions'],
    };
}

function candidate(
    id: string,
    index: number,
    opts: {
        priority?: number;
        weight?: number;
        pricing?: Partial<ModelPricing>;
        latencyTier?: 'fast' | 'standard' | 'slow';
    } = {},
): RouteCandidate {
    return {
        route: route(
            id,
            opts.priority !== undefined || opts.weight !== undefined
                ? { priority: opts.priority ?? 1, weight: opts.weight }
                : undefined,
        ),
        index,
        pricing: opts.pricing ? ({ currency: 'USD', ...opts.pricing } as ModelPricing) : undefined,
        latencyTier: opts.latencyTier,
    };
}

const ids = (cs: RouteCandidate[]) => cs.map((c) => c.route.target.providerModelId);

describe('indicativeCost', () => {
    it('prefers token rates, summing input + output per 1k', () => {
        expect(
            indicativeCost({
                currency: 'USD',
                region: '*',
                inputPer1kTokens: 0.003,
                outputPer1kTokens: 0.015,
            }),
        ).toBeCloseTo(0.018);
    });

    it('falls back to a unit rate when there are no token rates', () => {
        expect(indicativeCost({ currency: 'USD', region: '*', perImage: 0.04 })).toBe(0.04);
        expect(indicativeCost({ currency: 'USD', region: '*', perAudioSecond: 0.0001 })).toBe(
            0.0001,
        );
    });

    it('is null for missing or empty pricing', () => {
        expect(indicativeCost(undefined)).toBeNull();
        expect(indicativeCost({ currency: 'USD', region: '*' })).toBeNull();
    });
});

describe('orderRoutes', () => {
    const a = candidate('a', 0, { priority: 100, weight: 70, pricing: { inputPer1kTokens: 0.003, outputPer1kTokens: 0.015 }, latencyTier: 'slow' });
    const b = candidate('b', 1, { priority: 200, weight: 30, pricing: { inputPer1kTokens: 0.0008, outputPer1kTokens: 0.004 }, latencyTier: 'fast' });
    const c = candidate('c', 2, { priority: 50, pricing: { inputPer1kTokens: 0.01, outputPer1kTokens: 0.03 }, latencyTier: 'standard' });

    it('never drops a candidate, under any strategy', () => {
        for (const strategy of ROUTING_STRATEGIES) {
            const out = orderRoutes(strategy, [a, b, c], { random: () => 0.5 });
            expect(out).toHaveLength(3);
            expect(new Set(ids(out))).toEqual(new Set(['a', 'b', 'c']));
        }
    });

    it('does not mutate its input', () => {
        const input = [a, b, c];
        orderRoutes('cost_optimized', input);
        expect(ids(input)).toEqual(['a', 'b', 'c']);
    });

    describe('rule_based', () => {
        it('orders by priority descending', () => {
            expect(ids(orderRoutes('rule_based', [a, b, c]))).toEqual(['b', 'a', 'c']);
        });

        it('breaks priority ties by declaration order', () => {
            const x = candidate('x', 0, { priority: 10 });
            const y = candidate('y', 1, { priority: 10 });
            expect(ids(orderRoutes('rule_based', [y, x]))).toEqual(['x', 'y']);
        });

        it('throws for a strategy outside RoutingStrategy rather than guessing', () => {
            expect(() => orderRoutes('something_new' as never, [a, b, c])).toThrow(
                /Unknown routing strategy 'something_new'/,
            );
        });
    });

    describe('cost_optimized', () => {
        it('orders cheapest first', () => {
            expect(ids(orderRoutes('cost_optimized', [a, b, c]))).toEqual(['b', 'a', 'c']);
        });

        it('ranks unpriced routes LAST, not first', () => {
            const unpriced = candidate('u', 3, { priority: 999 });
            expect(ids(orderRoutes('cost_optimized', [unpriced, a, b]))).toEqual(['b', 'a', 'u']);
        });

        it('falls back to priority when no route is priced', () => {
            const u1 = candidate('u1', 0, { priority: 10 });
            const u2 = candidate('u2', 1, { priority: 20 });
            expect(ids(orderRoutes('cost_optimized', [u1, u2]))).toEqual(['u2', 'u1']);
        });
    });

    describe('latency_optimized', () => {
        it('orders fast → standard → slow', () => {
            expect(ids(orderRoutes('latency_optimized', [a, b, c]))).toEqual(['b', 'c', 'a']);
        });

        it('ranks routes with no latency tier last', () => {
            const unknown = candidate('u', 3, { priority: 999 });
            expect(ids(orderRoutes('latency_optimized', [unknown, a, b]))).toEqual(['b', 'a', 'u']);
        });
    });

    describe('weighted', () => {
        it('draws the first route in proportion to weight (a=70, b=30)', () => {
            // roll in [0,70) → a ; [70,100) → b
            expect(ids(orderRoutes('weighted', [a, b, c], { random: () => 0.1 }))[0]).toBe('a');
            expect(ids(orderRoutes('weighted', [a, b, c], { random: () => 0.69 }))[0]).toBe('a');
            expect(ids(orderRoutes('weighted', [a, b, c], { random: () => 0.7 }))[0]).toBe('b');
            expect(ids(orderRoutes('weighted', [a, b, c], { random: () => 0.99 }))[0]).toBe('b');
        });

        it('never draws a zero-weight route first but keeps it as failover', () => {
            for (const r of [0, 0.3, 0.6, 0.99]) {
                const out = ids(orderRoutes('weighted', [a, b, c], { random: () => r }));
                expect(out[0]).not.toBe('c');
                expect(out).toContain('c');
            }
        });

        it('orders the remainder by priority so failover is deterministic', () => {
            expect(ids(orderRoutes('weighted', [a, b, c], { random: () => 0.1 }))).toEqual(['a', 'b', 'c']);
            expect(ids(orderRoutes('weighted', [a, b, c], { random: () => 0.9 }))).toEqual(['b', 'a', 'c']);
        });

        it('fails over in priority order when every weighted route is ineligible', () => {
            // The alias has a weighted route (assertWeightedRoutes), but it was not a
            // candidate for this request: disabled, filtered by conditions, or missing.
            const x = candidate('x', 0, { priority: 10 });
            const y = candidate('y', 1, { priority: 20 });
            expect(ids(orderRoutes('weighted', [x, y], { random: () => 0.5 }))).toEqual(['y', 'x']);
        });

        it('roughly honours the split over many draws', () => {
            let seed = 42;
            const random = () => {
                // small LCG — deterministic, good enough for a proportion check
                seed = (seed * 1664525 + 1013904223) % 2 ** 32;
                return seed / 2 ** 32;
            };
            let aFirst = 0;
            const N = 2000;
            for (let i = 0; i < N; i++) {
                if (ids(orderRoutes('weighted', [a, b, c], { random }))[0] === 'a') aFirst++;
            }
            expect(aFirst / N).toBeGreaterThan(0.62);
            expect(aFirst / N).toBeLessThan(0.78);
        });
    });
});

describe('assertWeightedRoutes', () => {
    it('accepts an alias with at least one positive weight', () => {
        expect(() =>
            assertWeightedRoutes('w', [route('a', { weight: 0 }), route('b', { weight: 1 })]),
        ).not.toThrow();
    });

    it('throws for an alias whose routes carry no positive weight', () => {
        expect(() =>
            assertWeightedRoutes('w', [route('a', { weight: 0 }), route('b')]),
        ).toThrow(/Weighted alias 'w' has no route with conditions.weight > 0/);
    });
});
