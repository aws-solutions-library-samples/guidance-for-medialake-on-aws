/**
 * Unit tests for domain/catalog-resolver.ts — Logical model + router resolution.
 *
 * Tests conditionsMatch(), resolveRouter(), resolveTarget():
 * - conditionsMatch: each condition type individually, combined conditions, unspecified always match
 * - resolveRouter: priority ordering (highest first), failover when model not active, AllRoutesFailedError
 * - resolveTarget: model found directly, router found and resolved, NotFoundError when neither
 *
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import type { ProviderType, RequestContext, RouteConditions } from '../domain/models.js';

// The resolveRouter and resolveTarget suites that used to live here were
// removed with the functions themselves: the alias-native migration deleted
// logical models and routers, and the QA notes treat reintroducing them as a
// regression. `conditionsMatch` survived and is still exercised below.

const mockGetProviderModel = vi.fn();

vi.mock('../infra/catalog-repository.js', () => ({
    getAlias: vi.fn(),
    getProviderModel: (...a: unknown[]) => mockGetProviderModel(...a),
}));

const { conditionsMatch, resolveModelReference } = await import('../domain/catalog-resolver.js');

// ── Helpers ───────────────────────────────────────────────────────────

function makeContext(overrides: Partial<RequestContext> = {}): RequestContext {
    return {
        tenantId: 'tenant-1',
        userId: 'user-1',
        correlationId: 'corr-1',
        ...overrides,
    };
}



beforeEach(() => {
    vi.clearAllMocks();
});

// ── conditionsMatch ───────────────────────────────────────────────────

describe('conditionsMatch', () => {
    describe('unspecified conditions always match', () => {
        it('matches when all conditions are unspecified', () => {
            const conditions: RouteConditions = { priority: 1 };
            expect(conditionsMatch(conditions, makeContext())).toBe(true);
        });

        it('matches with empty context fields', () => {
            const conditions: RouteConditions = { priority: 1 };
            expect(conditionsMatch(conditions, makeContext({ tags: undefined }))).toBe(true);
        });
    });

    describe('maxInputTokensLt', () => {
        it('matches when estimatedInputTokens < maxInputTokensLt', () => {
            const conditions: RouteConditions = { priority: 1, maxInputTokensLt: 1000 };
            expect(conditionsMatch(conditions, makeContext({ estimatedInputTokens: 500 }))).toBe(true);
        });

        it('does not match when estimatedInputTokens >= maxInputTokensLt', () => {
            const conditions: RouteConditions = { priority: 1, maxInputTokensLt: 1000 };
            expect(conditionsMatch(conditions, makeContext({ estimatedInputTokens: 1000 }))).toBe(false);
        });

        it('does not match when estimatedInputTokens exceeds maxInputTokensLt', () => {
            const conditions: RouteConditions = { priority: 1, maxInputTokensLt: 1000 };
            expect(conditionsMatch(conditions, makeContext({ estimatedInputTokens: 2000 }))).toBe(false);
        });

        it('matches when estimatedInputTokens is undefined (condition ignored)', () => {
            const conditions: RouteConditions = { priority: 1, maxInputTokensLt: 1000 };
            expect(conditionsMatch(conditions, makeContext({ estimatedInputTokens: undefined }))).toBe(true);
        });
    });

    describe('tenantIdIn', () => {
        it('matches when tenantId is in the list', () => {
            const conditions: RouteConditions = { priority: 1, tenantIdIn: ['tenant-1', 'tenant-2'] };
            expect(conditionsMatch(conditions, makeContext({ tenantId: 'tenant-1' }))).toBe(true);
        });

        it('does not match when tenantId is not in the list', () => {
            const conditions: RouteConditions = { priority: 1, tenantIdIn: ['tenant-2', 'tenant-3'] };
            expect(conditionsMatch(conditions, makeContext({ tenantId: 'tenant-1' }))).toBe(false);
        });

        it('does not match with empty tenantIdIn list', () => {
            const conditions: RouteConditions = { priority: 1, tenantIdIn: [] };
            expect(conditionsMatch(conditions, makeContext({ tenantId: 'tenant-1' }))).toBe(false);
        });
    });

    describe('latencyTier', () => {
        it('matches when requiredLatencyTier equals conditions latencyTier', () => {
            const conditions: RouteConditions = { priority: 1, latencyTier: 'fast' };
            expect(conditionsMatch(conditions, makeContext({ requiredLatencyTier: 'fast' }))).toBe(true);
        });

        it('does not match when latency tiers differ', () => {
            const conditions: RouteConditions = { priority: 1, latencyTier: 'fast' };
            expect(conditionsMatch(conditions, makeContext({ requiredLatencyTier: 'slow' }))).toBe(false);
        });

        it('matches when requiredLatencyTier is undefined (condition ignored)', () => {
            const conditions: RouteConditions = { priority: 1, latencyTier: 'fast' };
            expect(conditionsMatch(conditions, makeContext({ requiredLatencyTier: undefined }))).toBe(true);
        });
    });

    describe('tags', () => {
        it('matches when all condition tags exist in context tags', () => {
            const conditions: RouteConditions = { priority: 1, tags: ['gpu', 'fast'] };
            expect(conditionsMatch(conditions, makeContext({ tags: ['gpu', 'fast', 'v2'] }))).toBe(true);
        });

        it('does not match when a condition tag is missing from context', () => {
            const conditions: RouteConditions = { priority: 1, tags: ['gpu', 'fast'] };
            expect(conditionsMatch(conditions, makeContext({ tags: ['gpu'] }))).toBe(false);
        });

        it('does not match when context tags is undefined', () => {
            const conditions: RouteConditions = { priority: 1, tags: ['gpu'] };
            expect(conditionsMatch(conditions, makeContext({ tags: undefined }))).toBe(false);
        });

        it('matches when condition tags is empty', () => {
            const conditions: RouteConditions = { priority: 1, tags: [] };
            expect(conditionsMatch(conditions, makeContext({ tags: [] }))).toBe(true);
        });
    });

    describe('combined conditions', () => {
        it('matches when all specified conditions are satisfied', () => {
            const conditions: RouteConditions = {
                priority: 1,
                maxInputTokensLt: 2000,
                tenantIdIn: ['tenant-1'],
                latencyTier: 'fast',
                tags: ['production'],
            };
            const ctx = makeContext({
                tenantId: 'tenant-1',
                estimatedInputTokens: 500,
                requiredLatencyTier: 'fast',
                tags: ['production', 'v2'],
            });
            expect(conditionsMatch(conditions, ctx)).toBe(true);
        });

        it('does not match when one condition fails', () => {
            const conditions: RouteConditions = {
                priority: 1,
                maxInputTokensLt: 2000,
                tenantIdIn: ['tenant-1'],
                latencyTier: 'fast',
            };
            const ctx = makeContext({
                tenantId: 'tenant-1',
                estimatedInputTokens: 500,
                requiredLatencyTier: 'slow', // mismatch
            });
            expect(conditionsMatch(conditions, ctx)).toBe(false);
        });
    });
});

// ── resolveRouter ─────────────────────────────────────────────────────

// ── Pinned Region vs deployment geography ─────────────────────────────

describe('resolveModelReference — pinned Region', () => {
    function row(providerId: string, region: string) {
        return {
            providerId: providerId as ProviderType,
            tenantId: 'tenant-1',
            providerModelId: 'm',
            modelName: 'm',
            providerName: providerId,
            region,
            inputModalities: ['TEXT'],
            outputModalities: ['TEXT'],
            responseStreamingSupported: true,
            inferenceTypesSupported: ['ON_DEMAND'],
            status: 'active',
            lastSyncedAt: '2025-01-01T00:00:00Z',
        };
    }

    async function resolvedRegion(providerId: string, rowRegion: string, pin: string) {
        mockGetProviderModel.mockResolvedValue(row(providerId, rowRegion));
        const resolved = await resolveModelReference(
            { providerId: providerId as ProviderType, providerModelId: 'm', region: pin },
            makeContext(),
        );
        return resolved.region;
    }

    it('keeps an EU deployment in the EU when a template pins us-east-1', async () => {
        expect(await resolvedRegion('bedrock', 'eu-west-1', 'us-east-1')).toBe('eu-west-1');
    });

    it('honours a pin within the deployment geography', async () => {
        expect(await resolvedRegion('bedrock', 'us-east-1', 'us-west-2')).toBe('us-west-2');
    });

    it('keeps a non-Bedrock pin as given', async () => {
        expect(await resolvedRegion('openai', 'eu-west-1', 'us-east-1')).toBe('us-east-1');
    });
});
