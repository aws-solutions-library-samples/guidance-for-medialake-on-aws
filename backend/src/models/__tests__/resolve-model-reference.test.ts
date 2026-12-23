/**
 * Unit tests for the unified resolver: domain/catalog-resolver.ts
 *   normalizeModelReference() + resolveModelReference()
 *
 * Covers the three selection modes (passthrough alias, routing alias, direct
 * provider-model reference), provider-model hydration, region defaulting,
 * capability derivation, and failover — per requirements R1, R2, R3.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import type {
    Alias,
    Route,
    ProviderModel,
    RequestContext,
} from '../domain/models.js';

// ── Mock catalog-repository (provide all symbols the resolver imports) ──

const mockGetAlias = vi.fn();
const mockGetProviderModel = vi.fn();

vi.mock('../infra/catalog-repository.js', () => ({
    getAlias: (...a: unknown[]) => mockGetAlias(...a),
    getProviderModel: (...a: unknown[]) => mockGetProviderModel(...a),
    getLogicalModel: vi.fn(),
    getRouter: vi.fn(),
}));

const {
    coerceModelReference,
    normalizeModelReference,
    resolveModelReference,
    NotFoundError,
    AliasUnavailableError,
    AllRoutesFailedError,
} = await import('../domain/catalog-resolver.js');
const { InvokeRequestSchema } = await import('../api/models.js');

// ── Fixtures ───────────────────────────────────────────────────────────

function makeContext(overrides: Partial<RequestContext> = {}): RequestContext {
    return { tenantId: 'tenant-1', userId: 'user-1', correlationId: 'corr-1', ...overrides };
}

function makePm(providerModelId: string, overrides: Partial<ProviderModel> = {}): ProviderModel {
    return {
        providerId: 'bedrock',
        tenantId: 'tenant-1',
        providerModelId,
        modelName: providerModelId,
        providerName: 'Amazon Bedrock',
        region: 'us-east-1',
        inputModalities: ['TEXT'],
        outputModalities: ['TEXT'],
        responseStreamingSupported: true,
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active',
        lastSyncedAt: '2025-01-01T00:00:00Z',
        ...overrides,
    };
}

function makeAlias(routes: Route[], overrides: Partial<Alias> = {}): Alias {
    return {
        aliasId: 'default-chat',
        type: 'alias',
        tenantId: 'tenant-1',
        displayName: 'Default Chat',
        description: '',
        capability: 'chat',
        routingStrategy: 'rule_based',
        routes,
        retryConfig: { maxRetries: 3, backoffMultiplier: 2, initialDelayMs: 1000 },
        status: 'active',
        enabled: true,
        teamId: null,
        tags: ['production'],
        createdBy: 'user-1',
        createdAt: '2025-01-01T00:00:00Z',
        updatedAt: '2025-01-01T00:00:00Z',
        version: 1,
        ...overrides,
    };
}

beforeEach(() => {
    vi.clearAllMocks();
});

// ── normalizeModelReference ─────────────────────────────────────────────

describe('normalizeModelReference', () => {
    it('treats a bare slug as an alias id', () => {
        expect(normalizeModelReference('default-video')).toEqual({ aliasId: 'default-video' });
    });

    it('treats a slashed string as a direct provider-model pointer', () => {
        expect(normalizeModelReference('bedrock/amazon.nova-canvas-v1:0')).toEqual({
            providerId: 'bedrock',
            providerModelId: 'amazon.nova-canvas-v1:0',
        });
    });

    it('keeps the full providerModelId when it contains slashes', () => {
        expect(normalizeModelReference('fireworks/accounts/fireworks/models/llama-v3')).toEqual({
            providerId: 'fireworks',
            providerModelId: 'accounts/fireworks/models/llama-v3',
        });
    });

    it('passes through an alias ModelReference object', () => {
        expect(normalizeModelReference({ aliasId: 'x' })).toEqual({ aliasId: 'x' });
    });

    it('passes through a direct ModelReference object', () => {
        expect(
            normalizeModelReference({ providerId: 'bedrock', providerModelId: 'm', region: 'eu-west-1' }),
        ).toEqual({ providerId: 'bedrock', providerModelId: 'm', region: 'eu-west-1' });
    });
});

// ── coerceModelReference / request schema ────────────────────────────────

describe('model reference shapes', () => {
    it('does not read an `{ id }` object as a reference', () => {
        expect(coerceModelReference({ id: 'my-model' })).toBe('');
    });

    it('rejects an `{ id }` model at the request schema', () => {
        const parsed = InvokeRequestSchema.safeParse({
            model: { id: 'my-model' },
            input: { messages: [{ role: 'user', content: 'hi' }] },
        });
        expect(parsed.success).toBe(false);
    });

    it('accepts the alias and string forms at the request schema', () => {
        for (const model of [{ aliasId: 'my-model' }, 'my-model', 'bedrock/m']) {
            const parsed = InvokeRequestSchema.safeParse({
                model,
                input: { messages: [{ role: 'user', content: 'hi' }] },
            });
            expect(parsed.success).toBe(true);
        }
    });
});

// ── Passthrough alias ────────────────────────────────────────────────────

describe('resolveModelReference — passthrough alias', () => {
    it('resolves a single-route, no-conditions alias directly to its provider model', async () => {
        mockGetAlias.mockResolvedValue(
            makeAlias([{ target: { providerId: 'bedrock', providerModelId: 'anthropic.claude-3' } }]),
        );
        mockGetProviderModel.mockResolvedValue(makePm('anthropic.claude-3'));

        const result = await resolveModelReference('default-chat', makeContext());

        expect(result.providerId).toBe('bedrock');
        expect(result.providerModelId).toBe('anthropic.claude-3');
        expect(result.modelId).toBe('default-chat');
        expect(result.source).toEqual({ kind: 'alias', aliasId: 'default-chat', routeIndex: 0 });
        expect(result.capabilities).toEqual(['chat']); // honors alias.capability
    });

    it('defaults region to the provider model region when the route omits it', async () => {
        mockGetAlias.mockResolvedValue(
            makeAlias([{ target: { providerId: 'bedrock', providerModelId: 'm' } }]),
        );
        mockGetProviderModel.mockResolvedValue(makePm('m', { region: 'ap-south-1' }));

        const result = await resolveModelReference('default-chat', makeContext());
        expect(result.region).toBe('ap-south-1');
    });

    it('throws NotFoundError when the alias does not exist', async () => {
        mockGetAlias.mockResolvedValue(null);
        await expect(resolveModelReference('missing-alias', makeContext())).rejects.toThrow(NotFoundError);
        expect(mockGetProviderModel).not.toHaveBeenCalled();
    });

    // The alias's own switch and lifecycle were stored and never read.
    it('refuses a disabled alias before touching any route', async () => {
        mockGetAlias.mockResolvedValue(
            makeAlias([{ target: { providerId: 'bedrock', providerModelId: 'm' } }], { enabled: false }),
        );
        await expect(resolveModelReference('default-chat', makeContext())).rejects.toThrow(
            AliasUnavailableError,
        );
        expect(mockGetProviderModel).not.toHaveBeenCalled();
    });

    it('refuses a removed alias and still resolves a deprecated one', async () => {
        mockGetAlias.mockResolvedValue(
            makeAlias([{ target: { providerId: 'bedrock', providerModelId: 'm' } }], { status: 'removed' }),
        );
        await expect(resolveModelReference('default-chat', makeContext())).rejects.toMatchObject({
            code: 'ALIAS_UNAVAILABLE',
            statusCode: 410,
        });

        mockGetAlias.mockResolvedValue(
            makeAlias([{ target: { providerId: 'bedrock', providerModelId: 'm' } }], { status: 'deprecated' }),
        );
        mockGetProviderModel.mockResolvedValue(makePm('m'));
        await expect(resolveModelReference('default-chat', makeContext())).resolves.toMatchObject({
            providerModelId: 'm',
        });
    });

    it('does not pass through a single route that is disabled', async () => {
        mockGetAlias.mockResolvedValue(
            makeAlias([{ target: { providerId: 'bedrock', providerModelId: 'm' }, enabled: false }]),
        );
        mockGetProviderModel.mockResolvedValue(makePm('m'));
        await expect(resolveModelReference('default-chat', makeContext())).rejects.toThrow(
            AllRoutesFailedError,
        );
    });
});

// ── Direct provider-model reference ──────────────────────────────────────

describe('resolveModelReference — direct reference', () => {
    it('resolves a direct string reference without touching aliases', async () => {
        mockGetProviderModel.mockResolvedValue(makePm('amazon.nova-canvas-v1:0', { outputModalities: ['IMAGE'] }));

        const result = await resolveModelReference('bedrock/amazon.nova-canvas-v1:0', makeContext());

        expect(mockGetAlias).not.toHaveBeenCalled();
        expect(result.source).toEqual({ kind: 'direct' });
        expect(result.modelId).toBe('bedrock/amazon.nova-canvas-v1:0');
        expect(result.providerModelId).toBe('amazon.nova-canvas-v1:0');
        expect(result.capabilities).toEqual(['image']); // derived from output modalities
    });

    it('honors an explicit region on a direct object reference', async () => {
        // Within the row's geography; a cross-geography Bedrock pin is covered in
        // catalog-resolver.test.ts.
        mockGetProviderModel.mockResolvedValue(makePm('m', { region: 'us-east-1' }));
        const result = await resolveModelReference(
            { providerId: 'bedrock', providerModelId: 'm', region: 'us-west-2' },
            makeContext(),
        );
        expect(result.region).toBe('us-west-2');
    });

    it('throws NotFoundError when the provider model is not in the catalog', async () => {
        mockGetProviderModel.mockResolvedValue(null);
        await expect(
            resolveModelReference('bedrock/does-not-exist', makeContext()),
        ).rejects.toThrow(NotFoundError);
    });

    it('carries the catalog access state onto the resolved model, and nothing when absent', async () => {
        // The invoke and job paths refuse on it; a resolved model without it would let
        // a gated AudioShake model through to the provider.
        mockGetProviderModel.mockResolvedValue(
            makePm('music', { providerId: 'audioshake', access: 'request_access' }),
        );
        const gated = await resolveModelReference('audioshake/music', makeContext());
        expect(gated.access).toBe('request_access');

        mockGetProviderModel.mockResolvedValue(makePm('amazon.nova-micro-v1:0'));
        const plain = await resolveModelReference('bedrock/amazon.nova-micro-v1:0', makeContext());
        expect('access' in plain).toBe(false);
    });

    it('carries the audio-analysis spec onto the resolved model, and nothing when absent', async () => {
        // The job path refuses an AudioShake request whose mode is not the row's, and
        // checks every stem target's mode, from this spec — absent, every such check
        // would read "no mode" and refuse a valid separation.
        const audioAnalysis = { modelVersion: 'unversioned', mode: 'audio-separate' };
        mockGetProviderModel.mockResolvedValue(
            makePm('vocals', { providerId: 'audioshake', audioAnalysis }),
        );
        const vocals = await resolveModelReference('audioshake/vocals', makeContext());
        expect(vocals.audioAnalysis).toEqual(audioAnalysis);

        mockGetProviderModel.mockResolvedValue(makePm('amazon.nova-micro-v1:0'));
        const plain = await resolveModelReference('bedrock/amazon.nova-micro-v1:0', makeContext());
        expect('audioAnalysis' in plain).toBe(false);
    });
});

// ── Routing alias ────────────────────────────────────────────────────────

describe('resolveModelReference — routing alias', () => {
    const routes: Route[] = [
        { target: { providerId: 'bedrock', providerModelId: 'low' }, conditions: { priority: 1 } },
        { target: { providerId: 'bedrock', providerModelId: 'high' }, conditions: { priority: 10 } },
        { target: { providerId: 'bedrock', providerModelId: 'mid' }, conditions: { priority: 5 } },
    ];

    it('selects the highest-priority matching route', async () => {
        mockGetAlias.mockResolvedValue(makeAlias(routes));
        mockGetProviderModel.mockImplementation((_t: string, _p: string, id: string) =>
            Promise.resolve(makePm(id)),
        );

        const result = await resolveModelReference('default-chat', makeContext());
        expect(result.providerModelId).toBe('high');
        expect(result.source).toMatchObject({ kind: 'alias', aliasId: 'default-chat' });
    });

    it('skips routes whose conditions do not match', async () => {
        mockGetAlias.mockResolvedValue(
            makeAlias([
                { target: { providerId: 'bedrock', providerModelId: 'restricted' }, conditions: { priority: 10, tenantIdIn: ['other'] } },
                { target: { providerId: 'bedrock', providerModelId: 'fallback' }, conditions: { priority: 1 } },
            ]),
        );
        mockGetProviderModel.mockImplementation((_t: string, _p: string, id: string) =>
            Promise.resolve(makePm(id)),
        );

        const result = await resolveModelReference('default-chat', makeContext({ tenantId: 'tenant-1' }));
        expect(result.providerModelId).toBe('fallback');
    });

    it('fails over when the highest-priority provider model is missing', async () => {
        mockGetAlias.mockResolvedValue(
            makeAlias([
                { target: { providerId: 'bedrock', providerModelId: 'missing' }, conditions: { priority: 10 } },
                { target: { providerId: 'bedrock', providerModelId: 'present' }, conditions: { priority: 5 } },
            ]),
        );
        mockGetProviderModel.mockImplementation((_t: string, _p: string, id: string) =>
            Promise.resolve(id === 'missing' ? null : makePm(id)),
        );

        const result = await resolveModelReference('default-chat', makeContext());
        expect(result.providerModelId).toBe('present');
    });

    it('fails over when the highest-priority provider model is removed', async () => {
        mockGetAlias.mockResolvedValue(
            makeAlias([
                { target: { providerId: 'bedrock', providerModelId: 'dead' }, conditions: { priority: 10 } },
                { target: { providerId: 'bedrock', providerModelId: 'live' }, conditions: { priority: 5 } },
            ]),
        );
        mockGetProviderModel.mockImplementation((_t: string, _p: string, id: string) =>
            Promise.resolve(id === 'dead' ? makePm(id, { status: 'removed' }) : makePm(id)),
        );

        const result = await resolveModelReference('default-chat', makeContext());
        expect(result.providerModelId).toBe('live');
    });

    it('throws AllRoutesFailedError when every route fails', async () => {
        mockGetAlias.mockResolvedValue(makeAlias(routes));
        mockGetProviderModel.mockResolvedValue(null);

        await expect(resolveModelReference('default-chat', makeContext())).rejects.toThrow(
            AllRoutesFailedError,
        );
    });
});

describe('routing strategies', () => {
    const cheapFast = makePm('cheap-fast', {
        pricing: { currency: 'USD', region: '*', inputPer1kTokens: 0.0008, outputPer1kTokens: 0.004 },
        metadata: { latencyTier: 'fast' },
    });
    const dearSlow = makePm('dear-slow', {
        pricing: { currency: 'USD', region: '*', inputPer1kTokens: 0.015, outputPer1kTokens: 0.075 },
        metadata: { latencyTier: 'slow' },
    });
    const midStd = makePm('mid-std', {
        pricing: { currency: 'USD', region: '*', inputPer1kTokens: 0.003, outputPer1kTokens: 0.015 },
        metadata: { latencyTier: 'standard' },
    });
    const byId: Record<string, ProviderModel> = {
        'cheap-fast': cheapFast,
        'dear-slow': dearSlow,
        'mid-std': midStd,
    };
    // Priorities deliberately favour the DEAR/SLOW model so a strategy that
    // silently fell back to rule_based would be caught.
    const routes: Route[] = [
        { target: { providerId: 'bedrock', providerModelId: 'dear-slow' }, conditions: { priority: 300, weight: 20 } },
        { target: { providerId: 'bedrock', providerModelId: 'mid-std' }, conditions: { priority: 200, weight: 0 } },
        { target: { providerId: 'bedrock', providerModelId: 'cheap-fast' }, conditions: { priority: 100, weight: 80 } },
    ];

    beforeEach(() => {
        mockGetProviderModel.mockImplementation((_t: string, _p: string, id: string) =>
            Promise.resolve(byId[id] ?? null),
        );
    });

    it('rule_based still honours priority', async () => {
        mockGetAlias.mockResolvedValue(makeAlias(routes, { routingStrategy: 'rule_based' }));
        const r = await resolveModelReference('default-chat', makeContext());
        expect(r.providerModelId).toBe('dear-slow');
        expect(r.source).toEqual({ kind: 'alias', aliasId: 'default-chat', routeIndex: 0 });
    });

    it('cost_optimized picks the cheapest synced rate regardless of priority', async () => {
        mockGetAlias.mockResolvedValue(makeAlias(routes, { routingStrategy: 'cost_optimized' }));
        const r = await resolveModelReference('default-chat', makeContext());
        expect(r.providerModelId).toBe('cheap-fast');
        expect(r.source).toEqual({ kind: 'alias', aliasId: 'default-chat', routeIndex: 2 });
    });

    it('latency_optimized picks the fastest tier', async () => {
        mockGetAlias.mockResolvedValue(makeAlias(routes, { routingStrategy: 'latency_optimized' }));
        const r = await resolveModelReference('default-chat', makeContext());
        expect(r.providerModelId).toBe('cheap-fast');
    });

    it('weighted draws by weight with an injected random source', async () => {
        mockGetAlias.mockResolvedValue(makeAlias(routes, { routingStrategy: 'weighted' }));
        // weights: dear-slow 20, mid-std 0, cheap-fast 80 → total 100
        const low = await resolveModelReference('default-chat', makeContext(), { random: () => 0.1 });
        expect(low.providerModelId).toBe('dear-slow');
        const high = await resolveModelReference('default-chat', makeContext(), { random: () => 0.5 });
        expect(high.providerModelId).toBe('cheap-fast');
    });

    it('refuses a weighted alias whose stored routes carry no positive weight', async () => {
        const unweighted: Route[] = routes.map((r) => ({
            ...r,
            conditions: { priority: 1, ...r.conditions, weight: 0 },
        }));
        mockGetAlias.mockResolvedValue(makeAlias(unweighted, { routingStrategy: 'weighted' }));
        await expect(resolveModelReference('default-chat', makeContext())).rejects.toThrow(
            /no route with conditions.weight > 0/,
        );
    });

    it('resolves a weighted alias with one conditioned route and no weight to that route', async () => {
        // Alias writes only demand a weight when there is more than one route.
        const single: Route[] = [
            { target: { providerId: 'bedrock', providerModelId: 'mid-std' }, conditions: { priority: 1 } },
        ];
        mockGetAlias.mockResolvedValue(makeAlias(single, { routingStrategy: 'weighted' }));
        const r = await resolveModelReference('default-chat', makeContext());
        expect(r.providerModelId).toBe('mid-std');
        expect(r.source).toEqual({ kind: 'alias', aliasId: 'default-chat', routeIndex: 0 });
    });

    it('fails over past a removed model under a non-priority strategy', async () => {
        mockGetProviderModel.mockImplementation((_t: string, _p: string, id: string) =>
            Promise.resolve(id === 'cheap-fast' ? { ...cheapFast, status: 'removed' } : byId[id] ?? null),
        );
        mockGetAlias.mockResolvedValue(makeAlias(routes, { routingStrategy: 'cost_optimized' }));
        const r = await resolveModelReference('default-chat', makeContext());
        // Next cheapest after the removed one.
        expect(r.providerModelId).toBe('mid-std');
    });

    it('still applies conditions before ordering', async () => {
        const gated: Route[] = [
            { ...routes[2], conditions: { priority: 100, tenantIdIn: ['someone-else'] } },
            routes[0],
            routes[1],
        ];
        mockGetAlias.mockResolvedValue(makeAlias(gated, { routingStrategy: 'cost_optimized' }));
        const r = await resolveModelReference('default-chat', makeContext());
        // cheap-fast is cheapest but ineligible for this tenant.
        expect(r.providerModelId).toBe('mid-std');
    });

    it('throws AllRoutesFailedError when every eligible route is gone', async () => {
        mockGetProviderModel.mockResolvedValue(null);
        mockGetAlias.mockResolvedValue(makeAlias(routes, { routingStrategy: 'latency_optimized' }));
        await expect(resolveModelReference('default-chat', makeContext())).rejects.toBeInstanceOf(
            AllRoutesFailedError,
        );
    });
});
