/**
 * Built-in aliases are seeded against the tenant's Bedrock catalog.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Alias, ProviderModel } from '../../domain/models.js';

const store = new Map<string, Alias>();
vi.mock('../../infra/catalog-repository.js', () => ({
    getAlias: vi.fn(async (_t: string, id: string) => store.get(id) ?? null),
    putAlias: vi.fn(async (alias: Alias) => {
        store.set(alias.aliasId, alias);
    }),
    updateAlias: vi.fn(async (_t: string, id: string, updates: Partial<Alias>) => {
        const next = { ...store.get(id)!, ...updates } as Alias;
        store.set(id, next);
        return next;
    }),
}));

const { seedBuiltInAliases, builtInAliasSpecs, defaultTargetFor } = await import(
    '../../workers/catalog-sync/builtin-aliases.js'
);

const SPECS = {
    'default-text': {
        displayName: 'Default text model',
        capability: 'chat' as const,
        targets: { '*': 'us.anthropic.claude-sonnet-4-6', 'eu-west-1': 'eu.anthropic.claude-sonnet-4-6' },
    },
    'video-segmentation': {
        displayName: 'Video segmentation model',
        capability: 'video' as const,
        targets: { '*': 'us.twelvelabs.pegasus-1-2-v1:0' },
    },
};

const model = (id: string) => ({ providerModelId: id }) as ProviderModel;

beforeEach(() => store.clear());

describe('seedBuiltInAliases', () => {
    it('creates a ready alias for a present model and a not-ready one for an absent model', async () => {
        const report = await seedBuiltInAliases('t-1', 'bedrock', 'us-east-1', [model('us.anthropic.claude-sonnet-4-6')], SPECS);
        expect(report).toEqual({ created: ['default-text'], readied: [], notReady: ['video-segmentation'], leftAlone: [] });
        const text = store.get('default-text')!;
        expect(text).toMatchObject({
            builtIn: true,
            readiness: 'ready',
            enabled: true,
            status: 'active',
            tags: ['built-in'],
            routes: [{ target: { providerId: 'bedrock', providerModelId: 'us.anthropic.claude-sonnet-4-6' }, enabled: true }],
        });
        const seg = store.get('video-segmentation')!;
        expect(seg.readiness).toBe('not_ready');
        expect(seg.readinessReason).toMatch(/pegasus.*not in this tenant's catalog/);
    });

    it('readies a waiting alias when its model appears, and leaves a tenant alias alone', async () => {
        await seedBuiltInAliases('t-1', 'bedrock', 'us-east-1', [], SPECS);
        store.set('default-text', { ...store.get('default-text')!, builtIn: undefined, displayName: 'Mine' } as Alias);

        const report = await seedBuiltInAliases(
            't-1',
            'bedrock',
            'us-east-1',
            [model('us.anthropic.claude-sonnet-4-6'), model('us.twelvelabs.pegasus-1-2-v1:0')],
            SPECS,
        );
        expect(report).toEqual({ created: [], readied: ['video-segmentation'], notReady: [], leftAlone: ['default-text'] });
        expect(store.get('default-text')!.displayName).toBe('Mine');
        expect(store.get('video-segmentation')).toMatchObject({ readiness: 'ready', version: 2 });
    });

    it('picks the Region target over the fallback', () => {
        expect(defaultTargetFor(SPECS['default-text'], 'eu-west-1')).toBe('eu.anthropic.claude-sonnet-4-6');
        expect(defaultTargetFor(SPECS['default-text'], 'ap-south-1')).toBe('us.anthropic.claude-sonnet-4-6');
    });

    it('reads the specs from the environment and seeds nothing when it is absent or broken', () => {
        expect(builtInAliasSpecs({})).toEqual({});
        expect(builtInAliasSpecs({ BUILT_IN_ALIASES_JSON: '{not json' })).toEqual({});
        expect(builtInAliasSpecs({ BUILT_IN_ALIASES_JSON: JSON.stringify(SPECS) })).toEqual(SPECS);
    });
});

describe('seedBuiltInAliases with inference-profile targets', () => {
    it('routes to the catalog model that carries the declared profile, and readies it on a later sync', async () => {
        // The catalog row is keyed by the model id; the profile is an attribute on it.
        const row = {
            providerModelId: 'anthropic.claude-sonnet-4-6',
            geoInferenceProfileId: 'us.anthropic.claude-sonnet-4-6',
            globalInferenceProfileId: 'global.anthropic.claude-sonnet-4-6',
        } as ProviderModel;

        const first = await seedBuiltInAliases('t-1', 'bedrock', 'us-east-1', [], SPECS);
        expect(first.notReady).toContain('default-text');

        const second = await seedBuiltInAliases('t-1', 'bedrock', 'us-east-1', [row], SPECS);
        expect(second.readied).toEqual(['default-text']);
        const text = store.get('default-text')!;
        expect(text.readiness).toBe('ready');
        expect(text.routes[0]!.target).toEqual({
            providerId: 'bedrock',
            providerModelId: 'anthropic.claude-sonnet-4-6',
        });
    });
});
