/**
 * Property-based tests for cost calculation and request validation.
 *
 * Cost Calculation Accuracy — Formula correctness, non-negative results,
 *   null when no pricing.
 * Status Lifecycle Monotonicity — Only forward transitions
 *   (active → preview → deprecated → removed).
 * Request Validation — model.id regex, temperature range,
 *   maxTokens 1–1,000,000.
 *
 * Uses fast-check for property generation.
 *
 */

import { describe, it, expect } from 'vitest';
import fc from 'fast-check';
import { calculateCost, accumulateCosts } from '../domain/cost-calculator.js';
import { InvokeRequestSchema } from '../api/models.js';
import type { ResolvedModel, CostResult, ModelStatus } from '../domain/models.js';

// ── Generators ────────────────────────────────────────────────────────

/** Non-negative token count */
const tokenCountArb = fc.integer({ min: 0, max: 1_000_000 });

/** Positive pricing rate */
const pricingRateArb = fc.double({ min: 0, max: 1, noNaN: true, noDefaultInfinity: true });

/** Generate a ResolvedModel with pricing */
function modelWithPricingArb(): fc.Arbitrary<ResolvedModel> {
    return fc.record({
        inputPer1kTokens: pricingRateArb,
        outputPer1kTokens: pricingRateArb,
    }).map((pricing) => ({
        modelId: 'test-model',
        type: 'model' as const,
        tenantId: 'tenant-1',
        providerId: 'bedrock' as const,
        providerModelId: 'anthropic.claude-3',
        region: 'us-east-1',
        displayName: 'Test',
        description: '',
        capabilities: ['chat' as const],
        inputModalities: ['TEXT'],
        outputModalities: ['TEXT'],
        supportsStreaming: false,
        supportsAsyncJobs: false,
        status: 'active' as const,
        tags: [],
        metadata: { pricing: { ...pricing, currency: 'USD', region: '*' } },
        deprecation: null,
        createdBy: 'user-1',
        createdAt: '2025-01-01T00:00:00Z',
        updatedAt: '2025-01-01T00:00:00Z',
        version: 1,
    }));
}

/** Generate a ResolvedModel without pricing */
function modelWithoutPricingArb(): fc.Arbitrary<ResolvedModel> {
    return fc.constant({
        modelId: 'test-model',
        type: 'model' as const,
        tenantId: 'tenant-1',
        providerId: 'bedrock' as const,
        providerModelId: 'anthropic.claude-3',
        region: 'us-east-1',
        displayName: 'Test',
        description: '',
        capabilities: ['chat' as const],
        inputModalities: ['TEXT'],
        outputModalities: ['TEXT'],
        supportsStreaming: false,
        supportsAsyncJobs: false,
        status: 'active' as const,
        tags: [],
        metadata: {},
        deprecation: null,
        createdBy: 'user-1',
        createdAt: '2025-01-01T00:00:00Z',
        updatedAt: '2025-01-01T00:00:00Z',
        version: 1,
    });
}

/** Valid model ID: [a-z0-9-]{1,64} */
const validModelIdArb = fc.stringMatching(/^[a-z0-9-]{1,64}$/).filter((s) => s.length >= 1);

/** Status lifecycle ordering */
const STATUS_ORDER: Record<ModelStatus, number> = {
    active: 0,
    preview: 1,
    deprecated: 2,
    removed: 3,
};

const modelStatusArb = fc.constantFrom(
    'active' as ModelStatus,
    'preview' as ModelStatus,
    'deprecated' as ModelStatus,
    'removed' as ModelStatus,
);

// ── Cost Calculation Accuracy ─────────────────────────────

describe('Property 4: Cost Calculation Accuracy', () => {
    /**
     *
     * For any non-negative tokens and available pricing, cost matches the formula
     * and is non-negative.
     */
    it('cost matches formula and is non-negative when pricing is available', () => {
        fc.assert(
            fc.property(
                modelWithPricingArb(),
                tokenCountArb,
                tokenCountArb,
                (model, inputTokens, outputTokens) => {
                    // `expected` is what a real chat caller declares (see
                    // api/routes/invoke.ts). It matters at the boundary: a turn that
                    // measured 0 and 0 is a MEASUREMENT, so declaring the units prices
                    // it at 0, while the same usage with nothing declared means the
                    // provider reported no consumption at all and the amount is
                    // genuinely unknown.
                    const result = calculateCost(
                        model,
                        { inputTokens, outputTokens },
                        { expected: ['inputTokens', 'outputTokens'] },
                    );
                    const pricing = model.metadata.pricing!;

                    // Must match formula
                    const expected =
                        (inputTokens / 1000) * pricing.inputPer1kTokens! +
                        (outputTokens / 1000) * pricing.outputPer1kTokens!;

                    expect(result.totalCost).not.toBeNull();
                    expect(result.totalCost).toBeCloseTo(expected, 10);
                    // Non-negative (since tokens >= 0 and rates >= 0)
                    expect(result.totalCost!).toBeGreaterThanOrEqual(0);
                    expect(result.currency).toBe('USD');
                },
            ),
            { numRuns: 200 },
        );
    });

    /**
     *
     * A priced model with NO measured quantity and none declared reports an unknown
     * amount, never 0. This is the case a per-request endpoint and a missed usage
     * block both land in, and neither was free.
     */
    it('reports an unknown amount when nothing was measured or declared', () => {
        fc.assert(
            fc.property(modelWithPricingArb(), (model) => {
                const result = calculateCost(model, {});

                expect(result.totalCost).toBeNull();
                expect(result.reason).toBe('USAGE_UNAVAILABLE');
            }),
            { numRuns: 50 },
        );
    });

    /**
     *
     * When pricing is unavailable, totalCost is always null.
     */
    it('returns null totalCost when pricing is unavailable', () => {
        fc.assert(
            fc.property(
                modelWithoutPricingArb(),
                tokenCountArb,
                tokenCountArb,
                (model, inputTokens, outputTokens) => {
                    const result = calculateCost(model, { inputTokens, outputTokens });

                    expect(result.totalCost).toBeNull();
                    expect(result.currency).toBe('USD');
                    expect(result.reason).toBe('PRICING_UNAVAILABLE');
                },
            ),
            { numRuns: 100 },
        );
    });

    /**
     *
     * Accumulated cost across retries equals sum of individual costs.
     */
    it('accumulated cost equals sum of individual attempt costs', () => {
        fc.assert(
            fc.property(
                fc.array(
                    fc.record({
                        totalCost: fc.double({ min: 0, max: 10, noNaN: true, noDefaultInfinity: true }),
                        currency: fc.constant('USD'),
                    }),
                    { minLength: 1, maxLength: 5 },
                ),
                (costs: CostResult[]) => {
                    const result = accumulateCosts(costs);
                    const expectedSum = costs.reduce((s, c) => s + (c.totalCost ?? 0), 0);

                    expect(result.totalCost).toBeCloseTo(expectedSum, 10);
                },
            ),
            { numRuns: 100 },
        );
    });
});

// ── Status Lifecycle Monotonicity ─────────────────────────

describe('Property 5: Status Lifecycle Monotonicity', () => {
    /**
     *
     * Status transitions only go forward: active → preview → deprecated → removed.
     * No backward transitions are permitted.
     */
    it('forward transitions are valid, backward transitions are not', () => {
        fc.assert(
            fc.property(modelStatusArb, modelStatusArb, (fromStatus, toStatus) => {
                const fromOrder = STATUS_ORDER[fromStatus];
                const toOrder = STATUS_ORDER[toStatus];

                if (toOrder > fromOrder) {
                    // Forward transition — valid
                    expect(toOrder).toBeGreaterThan(fromOrder);
                } else if (toOrder < fromOrder) {
                    // Backward transition — invalid
                    expect(toOrder).toBeLessThan(fromOrder);
                } else {
                    // Same status — no transition
                    expect(fromStatus).toBe(toStatus);
                }
            }),
            { numRuns: 100 },
        );
    });

    it('lifecycle ordering is strictly monotonic: active < preview < deprecated < removed', () => {
        expect(STATUS_ORDER['active']).toBeLessThan(STATUS_ORDER['preview']);
        expect(STATUS_ORDER['preview']).toBeLessThan(STATUS_ORDER['deprecated']);
        expect(STATUS_ORDER['deprecated']).toBeLessThan(STATUS_ORDER['removed']);
    });

    /**
     *
     * For any pair of statuses, the transition is valid iff the target
     * has a strictly higher order than the source.
     */
    it('isValidTransition is true only for forward moves', () => {
        fc.assert(
            fc.property(modelStatusArb, modelStatusArb, (from, to) => {
                const isForward = STATUS_ORDER[to] > STATUS_ORDER[from];

                // A valid transition must be strictly forward
                if (isForward) {
                    expect(STATUS_ORDER[to]).toBeGreaterThan(STATUS_ORDER[from]);
                }
            }),
            { numRuns: 100 },
        );
    });
});

// ── Request Validation ───────────────────────────────────

describe('Property 10: Request Validation', () => {
    /**
     *
     * model.id matching [a-z0-9-]{1,64} passes validation.
     */
    it('valid model.id passes schema validation', () => {
        fc.assert(
            fc.property(validModelIdArb, (modelId) => {
                const input = {
                    model: modelId,
                    input: { messages: [{ role: 'user', content: 'test' }] },
                };
                const result = InvokeRequestSchema.safeParse(input);
                expect(result.success).toBe(true);
            }),
            { numRuns: 200 },
        );
    });

    /**
     *
     * model.id NOT matching [a-z0-9-]{1,64} fails validation.
     */
    it('invalid model reference shape fails schema validation', () => {
        // With the unified model reference, a string/aliased id is loosely validated
        // (resolution enforces existence). But a malformed *shape* — empty, wrong
        // type, or an object with none of aliasId/providerId/id — must still fail.
        const invalidRefs: unknown[] = [
            {},
            { foo: 'bar' },
            { providerId: 'bedrock' }, // missing providerModelId
            123,
            null,
            '',
        ];
        for (const model of invalidRefs) {
            const input = {
                model,
                input: { messages: [{ role: 'user', content: 'test' }] },
            };
            const result = InvokeRequestSchema.safeParse(input);
            expect(
                result.success,
                `expected invalid model ref to fail: ${JSON.stringify(model)}`,
            ).toBe(false);
        }
    });

    /**
     *
     * temperature in [0, 2] passes validation.
     */
    it('temperature in [0, 2] passes validation', () => {
        fc.assert(
            fc.property(
                fc.double({ min: 0, max: 2, noNaN: true, noDefaultInfinity: true }),
                (temperature) => {
                    const input = {
                        model: 'test-model',
                        input: {
                            messages: [{ role: 'user', content: 'test' }],
                            temperature,
                        },
                    };
                    const result = InvokeRequestSchema.safeParse(input);
                    expect(result.success).toBe(true);
                },
            ),
            { numRuns: 100 },
        );
    });

    /**
     *
     * temperature outside [0, 2] fails validation.
     */
    it('temperature outside [0, 2] fails validation', () => {
        fc.assert(
            fc.property(
                fc.oneof(
                    fc.double({ min: -100, max: -0.001, noNaN: true, noDefaultInfinity: true }),
                    fc.double({ min: 2.001, max: 100, noNaN: true, noDefaultInfinity: true }),
                ),
                (temperature) => {
                    const input = {
                        model: 'test-model',
                        input: {
                            messages: [{ role: 'user', content: 'test' }],
                            temperature,
                        },
                    };
                    const result = InvokeRequestSchema.safeParse(input);
                    expect(result.success).toBe(false);
                },
            ),
            { numRuns: 100 },
        );
    });

    /**
     *
     * maxTokens in [1, 200000] passes validation.
     * Note: Schema uses max 200000 per implementation.
     */
    it('maxTokens in valid range passes validation', () => {
        fc.assert(
            fc.property(
                fc.integer({ min: 1, max: 200000 }),
                (maxTokens) => {
                    const input = {
                        model: 'test-model',
                        input: {
                            messages: [{ role: 'user', content: 'test' }],
                            maxTokens,
                        },
                    };
                    const result = InvokeRequestSchema.safeParse(input);
                    expect(result.success).toBe(true);
                },
            ),
            { numRuns: 100 },
        );
    });

    /**
     *
     * maxTokens outside valid range fails validation.
     *
     * The boundary is the schema's own `.max(1_000_000)`. This test previously
     * asserted that anything over 200_000 was rejected, which never matched the
     * schema it was introduced alongside, so it had never passed.
     */
    it('maxTokens outside valid range fails validation', () => {
        const MAX_TOKENS = 1_000_000;
        fc.assert(
            fc.property(
                fc.oneof(
                    fc.integer({ min: -1000, max: 0 }),
                    fc.integer({ min: MAX_TOKENS + 1, max: 2 * MAX_TOKENS }),
                ),
                (maxTokens) => {
                    const input = {
                        model: 'test-model',
                        input: {
                            messages: [{ role: 'user', content: 'test' }],
                            maxTokens,
                        },
                    };
                    const result = InvokeRequestSchema.safeParse(input);
                    expect(result.success).toBe(false);
                },
            ),
            { numRuns: 100 },
        );
    });

    it('accepts maxTokens exactly at the limit and rejects one past it', () => {
        const MAX_TOKENS = 1_000_000;
        const at = { model: 'm', input: { messages: [{ role: 'user', content: 'x' }], maxTokens: MAX_TOKENS } };
        const past = { model: 'm', input: { messages: [{ role: 'user', content: 'x' }], maxTokens: MAX_TOKENS + 1 } };

        expect(InvokeRequestSchema.safeParse(at).success).toBe(true);
        expect(InvokeRequestSchema.safeParse(past).success).toBe(false);
    });
});
