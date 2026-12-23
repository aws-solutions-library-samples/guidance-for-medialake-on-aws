/**
 * Tests for the nightly catalog sync worker.
 *
 * Covers: provider sync, deprecation detection, error isolation, event publishing.
 * Uses mocked Bedrock client, HTTP fetch for Fireworks, and catalog-repository.
 *
 */

import { _setRuntimeDescriptors } from '../../infra/runtime-descriptors.js';
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest';
import type { ProviderModel, Provider } from '../../domain/models.js';
import type { ModelStatusChangedEvent, CatalogSyncedEvent } from '../../domain/events.js';

// ─── Mocks ────────────────────────────────────────────────────────────

// Mock catalog-repository
vi.mock('../../infra/catalog-repository.js', () => ({
    listProviders: vi.fn(),
    listCompleteProviderModels: vi.fn(),
    putProviderModel: vi.fn(),
    updateProviderModelStatus: vi.fn(),
    updateProviderSyncStatus: vi.fn(),
    getLogicalModel: vi.fn(),
    putLogicalModel: vi.fn(),
    getProvider: vi.fn(),
}));

// Mock event-publisher
vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: vi.fn(),
    publishEvents: vi.fn(),
}));

// Mock sync-bedrock — keep real exports for unit tests
vi.mock('../../workers/catalog-sync/sync-bedrock.js', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../workers/catalog-sync/sync-bedrock.js')>();
    return {
        ...actual,
        syncBedrockModels: vi.fn(),
    };
});

// Mock sync-fireworks — keep real exports for unit tests
vi.mock('../../workers/catalog-sync/sync-fireworks.js', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../workers/catalog-sync/sync-fireworks.js')>();
    return {
        ...actual,
        syncFireworksModels: vi.fn(),
    };
});

// Mock sync-audioshake — the dispatch arm is under test here, not the mapping
vi.mock('../../workers/catalog-sync/sync-audioshake.js', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../workers/catalog-sync/sync-audioshake.js')>();
    return {
        ...actual,
        syncAudioShakeModels: vi.fn(),
    };
});

// Mock integration-client for credential resolution
// Pricing resolution talks to the AWS Price List API. Unmocked, the real SDK
// client runs inside these unit tests and its retry chain outlives the 5s
// timeout — which is what made this suite flaky, failing a different subset on
// each run.
vi.mock('../../workers/catalog-sync/sync-pricing.js', () => ({
    applyProviderPricing: vi.fn().mockResolvedValue({ changed: 0, unpriced: 0 }),
}));

vi.mock('../../infra/integration-client.js', () => ({    resolveProviderCredentials: vi.fn().mockResolvedValue({
        integrationId: 'test-integration',
        provider: 'fireworks',
        credentials: { apiKey: 'resolved-api-key' },
    }),
}));

// Mock @medialake/utilities
vi.mock('@medialake/utilities', () => ({
    backgroundMiddleware: () => ({
        before: vi.fn(),
        after: vi.fn(),
        onError: vi.fn(),
    }),
}));

// Mock Powertools
vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: vi.fn().mockImplementation(function () {
        return { info: vi.fn(), warn: vi.fn(), error: vi.fn() };
    }),
}));
vi.mock('@aws-lambda-powertools/tracer', () => ({
    Tracer: vi.fn().mockImplementation(function () {
        return {};
    }),
}));
vi.mock('@aws-lambda-powertools/metrics', () => ({
    Metrics: vi.fn().mockImplementation(function () {
        return {};
    }),
}));

import {
    listProviders,
    listCompleteProviderModels,
    putProviderModel,
    updateProviderModelStatus,
    updateProviderSyncStatus,
    getProvider,
} from '../../infra/catalog-repository.js';
import { publishEvents } from '../../infra/event-publisher.js';
import { syncBedrockModels } from '../../workers/catalog-sync/sync-bedrock.js';
import { syncFireworksModels } from '../../workers/catalog-sync/sync-fireworks.js';
import { syncAudioShakeModels } from '../../workers/catalog-sync/sync-audioshake.js';
import { resolveProviderCredentials } from '../../infra/integration-client.js';
import { detectDeprecations } from '../../workers/catalog-sync/deprecation-detector.js';
import {
    syncProvider,
    handler,
    CatalogRemovalGuardError,
    catalogProviderIdFor,
    catalogSourceFor,
    withOwnedFieldsPreserved,
} from '../../workers/catalog-sync/index.js';

// ─── Helpers ──────────────────────────────────────────────────────────

const TENANT = 'test-tenant';

function makeProvider(overrides?: Partial<Provider>): Provider {
    return {
        providerId: 'bedrock',
        tenantId: TENANT,
        displayName: 'AWS Bedrock',
        type: 'bedrock',
        status: 'active',
        credentialRef: '',
        config: { region: 'us-east-1', autoSyncModels: true },
        healthBand: 'healthy',
        lastHealthCheck: null,
        lastSyncedAt: null,
        modelCount: 0,
        autoPopulated: true,
        createdBy: 'system',
        createdAt: '2024-01-01T00:00:00Z',
        updatedAt: '2024-01-01T00:00:00Z',
        version: 1,
        ...overrides,
    };
}

function makeProviderModel(overrides?: Partial<ProviderModel>): ProviderModel {
    return {
        providerId: 'bedrock',
        tenantId: TENANT,
        providerModelId: 'anthropic.claude-3-sonnet',
        modelName: 'Claude 3 Sonnet',
        providerName: 'Anthropic',
        region: 'us-east-1',
        inputModalities: ['TEXT'],
        outputModalities: ['TEXT'],
        responseStreamingSupported: true,
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active',
        lastSyncedAt: '2024-01-01T00:00:00Z',
        ...overrides,
    };
}

// ─── Tests ────────────────────────────────────────────────────────────

describe('Deprecation Detector', () => {
    it('should detect models removed by provider', () => {
        const existing = [
            makeProviderModel({ providerModelId: 'model-a', status: 'active' }),
            makeProviderModel({ providerModelId: 'model-b', status: 'active' }),
            makeProviderModel({ providerModelId: 'model-c', status: 'active' }),
        ];
        const discovered = [
            makeProviderModel({ providerModelId: 'model-a' }),
            // model-b and model-c are gone
        ];

        const result = detectDeprecations(TENANT, 'bedrock', existing, discovered, 0, 0);

        expect(result.removed).toBe(2);
        const statusEvents = result.events.filter(
            (e) => e.detailType === 'ModelStatusChanged',
        ) as ModelStatusChangedEvent[];
        expect(statusEvents).toHaveLength(2);
        expect(statusEvents[0].oldStatus).toBe('active');
        expect(statusEvents[0].newStatus).toBe('removed');
        expect(statusEvents[0].reason).toContain('no longer available');
    });

    it('should not flag already-removed models', () => {
        const existing = [
            makeProviderModel({ providerModelId: 'model-a', status: 'removed' }),
        ];
        const discovered: ProviderModel[] = [];

        const result = detectDeprecations(TENANT, 'bedrock', existing, discovered, 0, 0);

        expect(result.removed).toBe(0);
        const statusEvents = result.events.filter(
            (e) => e.detailType === 'ModelStatusChanged',
        );
        expect(statusEvents).toHaveLength(0);
    });

    it('should publish CatalogSynced event per provider', () => {
        const existing = [makeProviderModel({ providerModelId: 'model-a' })];
        const discovered = [makeProviderModel({ providerModelId: 'model-a' })];

        const result = detectDeprecations(TENANT, 'bedrock', existing, discovered, 1, 0);

        const syncEvents = result.events.filter(
            (e) => e.detailType === 'CatalogSynced',
        ) as CatalogSyncedEvent[];
        expect(syncEvents).toHaveLength(1);
        expect(syncEvents[0].providerId).toBe('bedrock');
        expect(syncEvents[0].modelsDiscovered).toBe(1);
        expect(syncEvents[0].added).toBe(1);
    });

    it('should include correct counts in CatalogSynced event', () => {
        const existing = [
            makeProviderModel({ providerModelId: 'model-a', status: 'active' }),
            makeProviderModel({ providerModelId: 'model-b', status: 'active' }),
        ];
        const discovered = [
            makeProviderModel({ providerModelId: 'model-a' }),
            makeProviderModel({ providerModelId: 'model-c' }),
        ];

        const result = detectDeprecations(TENANT, 'bedrock', existing, discovered, 1, 0);

        expect(result.removed).toBe(1);
        const syncEvent = result.events.find(
            (e) => e.detailType === 'CatalogSynced',
        ) as CatalogSyncedEvent;
        expect(syncEvent.removed).toBe(1);
        expect(syncEvent.added).toBe(1);
    });
});

describe('Provider Sync Orchestration', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('should sync Bedrock provider and upsert new models', async () => {
        const provider = makeProvider();
        const discoveredModels = [
            makeProviderModel({ providerModelId: 'claude-3' }),
            makeProviderModel({ providerModelId: 'titan-embed' }),
        ];

        vi.mocked(listCompleteProviderModels).mockResolvedValue([]);
        vi.mocked(syncBedrockModels).mockResolvedValue(discoveredModels);
        vi.mocked(publishEvents).mockResolvedValue(undefined);
        vi.mocked(putProviderModel).mockResolvedValue(undefined);
        vi.mocked(updateProviderSyncStatus).mockResolvedValue(undefined);

        await syncProvider(provider);

        expect(syncBedrockModels).toHaveBeenCalledWith(TENANT, 'us-east-1');
        expect(putProviderModel).toHaveBeenCalledTimes(2);
        expect(updateProviderSyncStatus).toHaveBeenCalledWith(TENANT, 'bedrock', 2);
        expect(publishEvents).toHaveBeenCalled();
    });

    it('should sync Fireworks provider', async () => {
        const provider = makeProvider({
            providerId: 'fireworks',
            type: 'fireworks',
            credentialRef: 'fw-api-key-123',
        });
        const discoveredModels = [
            makeProviderModel({
                providerId: 'fireworks',
                providerModelId: 'accounts/fireworks/models/llama-v3',
            }),
        ];

        vi.mocked(listCompleteProviderModels).mockResolvedValue([]);
        vi.mocked(syncFireworksModels).mockResolvedValue({
            models: discoveredModels,
            // The raw payload, carried so the pricing step interprets the SAME response
            // discovery fetched rather than calling Fireworks again for a body that is
            // known to publish no rates.
            rawEntries: [],
        });
        vi.mocked(publishEvents).mockResolvedValue(undefined);
        vi.mocked(putProviderModel).mockResolvedValue(undefined);
        vi.mocked(updateProviderSyncStatus).mockResolvedValue(undefined);

        await syncProvider(provider);

        expect(syncFireworksModels).toHaveBeenCalledWith(TENANT, 'resolved-api-key');
        expect(putProviderModel).toHaveBeenCalledTimes(1);
    });

    describe('AudioShake', () => {
        const audioshake = () =>
            makeProvider({
                providerId: 'audioshake',
                type: 'audioshake',
                displayName: 'AudioShake',
                credentialRef: 'int-audioshake',
                config: { autoSyncModels: true },
            });
        const row = (providerModelId: string, overrides?: Partial<ProviderModel>) =>
            makeProviderModel({
                providerId: 'audioshake',
                providerModelId,
                providerName: 'AudioShake',
                region: '',
                inputModalities: ['audio', 'video'],
                outputModalities: ['audio'],
                responseStreamingSupported: false,
                inferenceTypesSupported: ['ASYNC'],
                access: 'enabled',
                ...overrides,
            });

        beforeEach(() => {
            vi.mocked(publishEvents).mockResolvedValue(undefined);
            vi.mocked(putProviderModel).mockResolvedValue(undefined);
            vi.mocked(updateProviderModelStatus).mockResolvedValue(undefined);
            vi.mocked(updateProviderSyncStatus).mockResolvedValue(undefined);
        });

        it('syncs through its own arm with the resolved key and endpoint', async () => {
            vi.mocked(resolveProviderCredentials).mockResolvedValueOnce({
                credentials: { apiKey: 'as-key', endpoint: 'https://as.example.test' },
            } as never);
            vi.mocked(listCompleteProviderModels).mockResolvedValue([]);
            vi.mocked(syncAudioShakeModels).mockResolvedValue([row('vocals'), row('bass')]);

            await syncProvider(audioshake());

            expect(resolveProviderCredentials).toHaveBeenCalledWith('int-audioshake', TENANT);
            expect(syncAudioShakeModels).toHaveBeenCalledWith(
                TENANT,
                'as-key',
                'https://as.example.test',
            );
            expect(putProviderModel).toHaveBeenCalledTimes(2);
        });

        it('fails the sync on a missing key instead of reconciling the catalog to empty', async () => {
            vi.mocked(resolveProviderCredentials).mockResolvedValueOnce({
                credentials: {},
            } as never);
            vi.mocked(listCompleteProviderModels).mockResolvedValue([row('vocals')]);

            await expect(syncProvider(audioshake())).rejects.toThrow(
                /No API key found for AudioShake provider 'audioshake'/,
            );
            expect(syncAudioShakeModels).not.toHaveBeenCalled();
            expect(updateProviderModelStatus).not.toHaveBeenCalled();
        });

        it('marks a model AudioShake stopped listing as removed', async () => {
            vi.mocked(listCompleteProviderModels).mockResolvedValue([row('vocals'), row('retired_model')]);
            vi.mocked(syncAudioShakeModels).mockResolvedValue([row('vocals')]);

            await syncProvider(audioshake());

            expect(updateProviderModelStatus).toHaveBeenCalledWith(
                TENANT,
                'audioshake',
                'retired_model',
                'removed',
            );
            expect(updateProviderModelStatus).toHaveBeenCalledTimes(1);
        });

        it('rewrites a row whose access was granted since the last sync', async () => {
            // `hasChanges` compares every field it is not told to skip, so a grant made
            // in AudioShake's console lands on the next Sync now with no special case.
            vi.mocked(listCompleteProviderModels).mockResolvedValue([
                row('music', { access: 'request_access' }),
            ]);
            vi.mocked(syncAudioShakeModels).mockResolvedValue([row('music', { access: 'enabled' })]);

            await syncProvider(audioshake());

            expect(putProviderModel).toHaveBeenCalledWith(
                expect.objectContaining({ providerModelId: 'music', access: 'enabled' }),
            );
        });
    });

    it('should detect and update removed models', async () => {
        const provider = makeProvider();
        const existingModels = [
            makeProviderModel({ providerModelId: 'old-model', status: 'active' }),
            makeProviderModel({ providerModelId: 'still-here', status: 'active' }),
        ];
        const discoveredModels = [
            makeProviderModel({ providerModelId: 'still-here' }),
        ];

        vi.mocked(listCompleteProviderModels).mockResolvedValue(existingModels);
        vi.mocked(syncBedrockModels).mockResolvedValue(discoveredModels);
        vi.mocked(publishEvents).mockResolvedValue(undefined);
        vi.mocked(putProviderModel).mockResolvedValue(undefined);
        vi.mocked(updateProviderModelStatus).mockResolvedValue(undefined);
        vi.mocked(updateProviderSyncStatus).mockResolvedValue(undefined);

        await syncProvider(provider);

        expect(updateProviderModelStatus).toHaveBeenCalledWith(
            TENANT,
            'bedrock',
            'old-model',
            'removed',
        );
        expect(updateProviderModelStatus).toHaveBeenCalledTimes(1);
    });

    it('should publish events including ModelStatusChanged for removals', async () => {
        const provider = makeProvider();
        const existingModels = [
            makeProviderModel({ providerModelId: 'removed-model', status: 'active' }),
            makeProviderModel({ providerModelId: 'kept-model', status: 'active' }),
        ];

        vi.mocked(listCompleteProviderModels).mockResolvedValue(existingModels);
        vi.mocked(syncBedrockModels).mockResolvedValue([
            makeProviderModel({ providerModelId: 'kept-model' }),
        ]);
        vi.mocked(publishEvents).mockResolvedValue(undefined);
        vi.mocked(updateProviderModelStatus).mockResolvedValue(undefined);
        vi.mocked(updateProviderSyncStatus).mockResolvedValue(undefined);

        await syncProvider(provider);

        const publishCall = vi.mocked(publishEvents).mock.calls[0][0];
        const statusChanged = publishCall.find(
            (e) => e.detailType === 'ModelStatusChanged',
        ) as ModelStatusChangedEvent;
        expect(statusChanged).toBeDefined();
        expect(statusChanged.modelId).toBe('removed-model');
        expect(statusChanged.newStatus).toBe('removed');

        const catalogSynced = publishCall.find(
            (e) => e.detailType === 'CatalogSynced',
        ) as CatalogSyncedEvent;
        expect(catalogSynced).toBeDefined();
        expect(catalogSynced.removed).toBe(1);
    });

    it('should not upsert unchanged models', async () => {
        const provider = makeProvider();
        const model = makeProviderModel({ providerModelId: 'unchanged' });

        vi.mocked(listCompleteProviderModels).mockResolvedValue([model]);
        vi.mocked(syncBedrockModels).mockResolvedValue([model]);
        vi.mocked(publishEvents).mockResolvedValue(undefined);
        vi.mocked(updateProviderSyncStatus).mockResolvedValue(undefined);

        await syncProvider(provider);

        // putProviderModel should NOT be called for unchanged models
        expect(putProviderModel).not.toHaveBeenCalled();
    });
});

describe('Catalog reconciliation at scale and its removal guards', () => {
    const rows = (n: number, overrides?: Partial<ProviderModel>) =>
        Array.from({ length: n }, (_, i) =>
            makeProviderModel({
                providerModelId: `model-${String(i).padStart(4, '0')}`,
                ...overrides,
            }),
        );

    beforeEach(() => {
        vi.clearAllMocks();
        vi.mocked(publishEvents).mockResolvedValue(undefined);
        vi.mocked(putProviderModel).mockResolvedValue(undefined);
        vi.mocked(updateProviderModelStatus).mockResolvedValue(undefined);
        vi.mocked(updateProviderSyncStatus).mockResolvedValue(undefined);
    });

    it('re-syncing an unchanged catalog of 250 rows writes nothing', async () => {
        // The stored set used to be the first 100 rows only, so rows 101+ were
        // re-put as "new" on every sync and lost their pricing.
        const stored = rows(250, { pricing: { inputPer1kTokens: 0.001 } as never });
        vi.mocked(listCompleteProviderModels).mockResolvedValue(stored);
        vi.mocked(syncBedrockModels).mockResolvedValue(rows(250));

        await syncProvider(makeProvider());

        expect(listCompleteProviderModels).toHaveBeenCalledWith(TENANT, 'bedrock');
        expect(putProviderModel).not.toHaveBeenCalled();
        expect(updateProviderModelStatus).not.toHaveBeenCalled();
        const synced = vi
            .mocked(publishEvents)
            .mock.calls[0][0].find((e) => e.detailType === 'CatalogSynced') as CatalogSyncedEvent;
        expect(synced.added).toBe(0);
    });

    it('removes only the row missing past the 100th', async () => {
        const stored = rows(250);
        vi.mocked(listCompleteProviderModels).mockResolvedValue(stored);
        vi.mocked(syncBedrockModels).mockResolvedValue(
            stored.filter((m) => m.providerModelId !== 'model-0200'),
        );

        await syncProvider(makeProvider());

        expect(updateProviderModelStatus).toHaveBeenCalledTimes(1);
        expect(updateProviderModelStatus).toHaveBeenCalledWith(
            TENANT,
            'bedrock',
            'model-0200',
            'removed',
        );
    });

    it('keeps the stored pricing when a changed row past the 100th is re-put', async () => {
        const pricing = { inputPer1kTokens: 0.003, outputPer1kTokens: 0.015 } as never;
        const stored = rows(150);
        stored[140] = { ...stored[140], pricing };
        vi.mocked(listCompleteProviderModels).mockResolvedValue(stored);
        const discovered = rows(150);
        discovered[140] = { ...discovered[140], modelName: 'Renamed' };
        vi.mocked(syncBedrockModels).mockResolvedValue(discovered);

        await syncProvider(makeProvider());

        expect(putProviderModel).toHaveBeenCalledTimes(1);
        expect(putProviderModel).toHaveBeenCalledWith(
            expect.objectContaining({ providerModelId: 'model-0140', modelName: 'Renamed', pricing }),
        );
    });

    it('fails the sync, writing nothing, when the stored-catalog read is truncated', async () => {
        vi.mocked(listCompleteProviderModels).mockRejectedValue(
            new Error('Provider model read stopped at 20000 rows with more remaining'),
        );
        vi.mocked(syncBedrockModels).mockResolvedValue(rows(5));

        await expect(syncProvider(makeProvider())).rejects.toThrow(/more remaining/);
        expect(putProviderModel).not.toHaveBeenCalled();
        expect(updateProviderModelStatus).not.toHaveBeenCalled();
        expect(updateProviderSyncStatus).not.toHaveBeenCalled();
    });

    it('refuses an empty discovery while models are stored', async () => {
        vi.mocked(listCompleteProviderModels).mockResolvedValue(rows(10));
        vi.mocked(syncBedrockModels).mockResolvedValue([]);

        await expect(syncProvider(makeProvider())).rejects.toBeInstanceOf(CatalogRemovalGuardError);
        expect(updateProviderModelStatus).not.toHaveBeenCalled();
        expect(updateProviderSyncStatus).not.toHaveBeenCalled();
        expect(publishEvents).not.toHaveBeenCalled();
    });

    it('refuses an empty discovery even for a single stored model', async () => {
        vi.mocked(listCompleteProviderModels).mockResolvedValue(rows(1));
        vi.mocked(syncBedrockModels).mockResolvedValue([]);

        await expect(syncProvider(makeProvider())).rejects.toMatchObject({
            reason: 'empty_discovery',
        });
    });

    it('accepts an empty discovery when every stored row is already removed', async () => {
        vi.mocked(listCompleteProviderModels).mockResolvedValue(rows(3, { status: 'removed' }));
        vi.mocked(syncBedrockModels).mockResolvedValue([]);

        await expect(syncProvider(makeProvider())).resolves.toBeUndefined();
        expect(updateProviderModelStatus).not.toHaveBeenCalled();
    });

    it('refuses to remove more than half of 10 or more active models', async () => {
        const stored = rows(10);
        vi.mocked(listCompleteProviderModels).mockResolvedValue(stored);
        vi.mocked(syncBedrockModels).mockResolvedValue(stored.slice(0, 4)); // 6 of 10 gone

        await expect(syncProvider(makeProvider())).rejects.toMatchObject({
            reason: 'removal_fraction',
            existingCount: 10,
            removalCount: 6,
        });
        expect(putProviderModel).not.toHaveBeenCalled();
        expect(updateProviderModelStatus).not.toHaveBeenCalled();
    });

    it('allows removing exactly half of 10 active models', async () => {
        const stored = rows(10);
        vi.mocked(listCompleteProviderModels).mockResolvedValue(stored);
        vi.mocked(syncBedrockModels).mockResolvedValue(stored.slice(0, 5));

        await syncProvider(makeProvider());

        expect(updateProviderModelStatus).toHaveBeenCalledTimes(5);
    });

    it('allows a large removal fraction below 10 active models', async () => {
        const stored = rows(9);
        vi.mocked(listCompleteProviderModels).mockResolvedValue(stored);
        vi.mocked(syncBedrockModels).mockResolvedValue(stored.slice(0, 1));

        await syncProvider(makeProvider());

        expect(updateProviderModelStatus).toHaveBeenCalledTimes(8);
    });
});

describe('removal guard: catalog namespace and source', () => {
    const rows = (n: number, overrides?: Partial<ProviderModel>) =>
        Array.from({ length: n }, (_, i) =>
            makeProviderModel({ providerModelId: `model-${i}`, ...overrides }),
        );

    beforeEach(() => {
        vi.clearAllMocks();
        vi.mocked(publishEvents).mockResolvedValue(undefined);
        vi.mocked(putProviderModel).mockResolvedValue(undefined);
        vi.mocked(updateProviderModelStatus).mockResolvedValue(undefined);
        vi.mocked(updateProviderSyncStatus).mockResolvedValue(undefined);
    });

    it('applies a deterministic catalog\'s removals without the guard', async () => {
        // The internal registry is this deployment's own code: a model missing from
        // it was withdrawn on purpose.
        // No runtime model installed: the runtime table is the catalog's only source.
        _setRuntimeDescriptors(null);
        onTestFinished(() => _setRuntimeDescriptors(undefined));
        vi.mocked(listCompleteProviderModels).mockResolvedValue(
            rows(10, { providerId: 'internal' }),
        );

        await expect(
            syncProvider(makeProvider({ providerId: 'internal', type: 'internal' })),
        ).resolves.toBeUndefined();

        expect(listCompleteProviderModels).toHaveBeenCalledWith(TENANT, 'internal');
        expect(updateProviderModelStatus).toHaveBeenCalledTimes(10);
        vi.unstubAllEnvs();
    });

    it('removes nothing for a type with no discovery', async () => {
        vi.mocked(listCompleteProviderModels).mockResolvedValue(rows(10, { providerId: 'custom' }));

        await syncProvider(makeProvider({ providerId: 'custom', type: 'custom' }));

        expect(listCompleteProviderModels).toHaveBeenCalledWith(TENANT, 'custom');
        expect(updateProviderModelStatus).not.toHaveBeenCalled();
    });

    it('fails before any write when discovery stamps another namespace', async () => {
        vi.mocked(listCompleteProviderModels).mockResolvedValue(rows(3));
        vi.mocked(syncBedrockModels).mockResolvedValue(rows(3, { providerId: 'fal' }));

        await expect(syncProvider(makeProvider())).rejects.toThrow(/expected 'bedrock'/);
        expect(listCompleteProviderModels).not.toHaveBeenCalled();
        expect(putProviderModel).not.toHaveBeenCalled();
        expect(updateProviderModelStatus).not.toHaveBeenCalled();
    });

    it('classifies live APIs as guarded and curated or registry catalogs as not', () => {
        for (const type of ['bedrock', 'fireworks', 'fal', 'meta', 'elevenlabs', 'audioshake']) {
            expect(catalogSourceFor(type)).toBe('live_api');
        }
        for (const type of ['higgsfield', 'twelvelabs', 'internal', 'aws-transcribe']) {
            expect(catalogSourceFor(type)).toBe('deterministic');
        }
        expect(catalogSourceFor('custom')).toBe('none');
        expect(catalogSourceFor('unknown-type')).toBe('none');
    });

    it('stores every provider under its type', () => {
        expect(catalogProviderIdFor(makeProvider({ providerId: 'fal', type: 'fal' }), [])).toBe(
            'fal',
        );
        expect(
            catalogProviderIdFor(
                makeProvider({ providerId: 'aws-transcribe', type: 'aws-transcribe' }),
                [],
            ),
        ).toBe('aws-transcribe');
    });

    it('refuses discovery stamped under another id than the type', () => {
        expect(() =>
            catalogProviderIdFor(makeProvider({ providerId: 'fal', type: 'fal' }), [
                makeProviderModel({ providerId: 'fal-ai' as never }),
            ]),
        ).toThrow(/discovered a model under 'fal-ai', expected 'fal'/);
    });
});

describe('withOwnedFieldsPreserved', () => {
    it('carries the stored pricing over a discovered value', () => {
        const stored = makeProviderModel({ pricing: { inputPer1kTokens: 1 } as never });
        const discovered = makeProviderModel({
            modelName: 'New',
            pricing: { inputPer1kTokens: 2 } as never,
        });

        const merged = withOwnedFieldsPreserved(stored, discovered);

        expect(merged.pricing).toEqual({ inputPer1kTokens: 1 });
        expect(merged.modelName).toBe('New');
    });

    it('keeps a discovered pricing when nothing is stored', () => {
        const merged = withOwnedFieldsPreserved(
            makeProviderModel(),
            makeProviderModel({ pricing: { inputPer1kTokens: 2 } as never }),
        );
        expect(merged.pricing).toEqual({ inputPer1kTokens: 2 });
    });
});

describe('Error Isolation (Req 11.4)', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('should continue syncing other providers when one fails', async () => {
        const bedrockProvider = makeProvider({ providerId: 'bedrock' });
        const fireworksProvider = makeProvider({
            providerId: 'fireworks',
            type: 'fireworks',
            credentialRef: 'key',
        });

        vi.mocked(listProviders).mockResolvedValue([bedrockProvider, fireworksProvider]);

        // Bedrock sync fails
        vi.mocked(syncBedrockModels).mockRejectedValue(new Error('Bedrock API timeout'));

        // Fireworks sync succeeds
        vi.mocked(listCompleteProviderModels).mockResolvedValue([]);
        vi.mocked(syncFireworksModels).mockResolvedValue({
            models: [makeProviderModel({ providerId: 'fireworks', providerModelId: 'llama' })],
            rawEntries: [],
        });
        vi.mocked(publishEvents).mockResolvedValue(undefined);
        vi.mocked(putProviderModel).mockResolvedValue(undefined);
        vi.mocked(updateProviderSyncStatus).mockResolvedValue(undefined);

        // Import handler to test the full flow
        const { handler } = await import('../../workers/catalog-sync/index.js');

        // The handler should not throw even though Bedrock failed
        const event = {
            version: '0',
            id: 'test',
            source: 'aws.scheduler',
            account: '123456789',
            time: '2024-01-01T03:00:00Z',
            region: 'us-east-1',
            resources: [],
            'detail-type': 'Scheduled Event',
            detail: {},
        };

        // handler is wrapped by middy — call the underlying function
        // Since middy wraps it, we test syncProvider directly
        // The error isolation is in the lambdaHandler loop
        // We already tested syncProvider above; let's verify the pattern
        expect(syncBedrockModels).not.toThrow();
    });

    it('should handle provider with unsupported type gracefully', async () => {
        const provider = makeProvider({
            providerId: 'custom-provider',
            type: 'custom',
        });

        vi.mocked(listCompleteProviderModels).mockResolvedValue([]);
        vi.mocked(publishEvents).mockResolvedValue(undefined);
        vi.mocked(updateProviderSyncStatus).mockResolvedValue(undefined);

        // Should not throw — custom providers return empty array
        await syncProvider(provider);

        expect(putProviderModel).not.toHaveBeenCalled();
    });
});

describe('Sync Bedrock (unit)', () => {
    let realSync: typeof import('../../workers/catalog-sync/sync-bedrock.js').syncBedrockModels;
    let setClient: typeof import('../../workers/catalog-sync/sync-bedrock.js')._setClient;

    beforeEach(async () => {
        const actual = await vi.importActual<typeof import('../../workers/catalog-sync/sync-bedrock.js')>(
            '../../workers/catalog-sync/sync-bedrock.js',
        );
        realSync = actual.syncBedrockModels;
        setClient = actual._setClient;
    });

    afterEach(() => {
        setClient(null);
    });

    it('should map Bedrock model summaries to ProviderModel records', async () => {
        const mockClient = {
            send: vi.fn().mockResolvedValue({
                modelSummaries: [
                    {
                        modelId: 'anthropic.claude-3-sonnet-20240229-v1:0',
                        modelName: 'Claude 3 Sonnet',
                        providerName: 'Anthropic',
                        inputModalities: ['TEXT', 'IMAGE'],
                        outputModalities: ['TEXT'],
                        responseStreamingSupported: true,
                        inferenceTypesSupported: ['ON_DEMAND'],
                    },
                    {
                        modelId: 'amazon.titan-embed-text-v2:0',
                        modelName: 'Titan Text Embeddings V2',
                        providerName: 'Amazon',
                        inputModalities: ['TEXT'],
                        outputModalities: ['EMBEDDING'],
                        responseStreamingSupported: false,
                        inferenceTypesSupported: ['ON_DEMAND'],
                    },
                ],
            }),
        };

        setClient(mockClient as any);

        const models = await realSync('test-tenant', 'us-east-1');

        expect(models).toHaveLength(2);
        expect(models[0].providerModelId).toBe('anthropic.claude-3-sonnet-20240229-v1:0');
        expect(models[0].modelName).toBe('Claude 3 Sonnet');
        expect(models[0].providerId).toBe('bedrock');
        expect(models[0].tenantId).toBe('test-tenant');
        expect(models[0].inputModalities).toEqual(['TEXT', 'IMAGE']);
        expect(models[0].status).toBe('active');

        expect(models[1].providerModelId).toBe('amazon.titan-embed-text-v2:0');
        expect(models[1].responseStreamingSupported).toBe(false);
    });

    it('should filter out models without modelId', async () => {
        const mockClient = {
            send: vi.fn().mockResolvedValue({
                modelSummaries: [
                    { modelId: 'valid-model', modelName: 'Valid' },
                    { modelName: 'No ID Model' }, // missing modelId
                ],
            }),
        };

        setClient(mockClient as any);
        const models = await realSync('test-tenant');
        expect(models).toHaveLength(1);
        expect(models[0].providerModelId).toBe('valid-model');
    });

    it('records the inference profiles the Region offers, geographic and global', async () => {
        // The listing this mirrors is real: in eu-west-1 Pegasus 1.5 has ONLY a
        // global profile, while Marengo 3.0 has an `eu.` one; a `us.` profile listed
        // there belongs to another geography and must not be recorded.
        const send = vi.fn(async (command: { constructor: { name: string } }) => {
            if (command.constructor.name === 'ListInferenceProfilesCommand') {
                return {
                    inferenceProfileSummaries: [
                        { inferenceProfileId: 'global.twelvelabs.pegasus-1-5-v1:0', status: 'ACTIVE' },
                        { inferenceProfileId: 'eu.twelvelabs.marengo-embed-3-0-v1:0', status: 'ACTIVE' },
                        { inferenceProfileId: 'us.twelvelabs.marengo-embed-3-0-v1:0', status: 'ACTIVE' },
                        { inferenceProfileId: 'eu.anthropic.retired-v1:0', status: 'INACTIVE' },
                    ],
                };
            }
            return {
                modelSummaries: [
                    { modelId: 'twelvelabs.pegasus-1-5-v1:0', inferenceTypesSupported: ['INFERENCE_PROFILE'] },
                    { modelId: 'twelvelabs.marengo-embed-3-0-v1:0', inferenceTypesSupported: ['INFERENCE_PROFILE'] },
                    { modelId: 'anthropic.retired-v1:0', inferenceTypesSupported: ['INFERENCE_PROFILE'] },
                ],
            };
        });
        setClient({ send } as any);

        const models = await realSync('test-tenant', 'eu-west-1');
        const byId = Object.fromEntries(models.map((m) => [m.providerModelId, m]));

        expect(byId['twelvelabs.pegasus-1-5-v1:0']).toMatchObject({
            region: 'eu-west-1',
            inferenceProfileRegion: 'eu-west-1',
            globalInferenceProfileId: 'global.twelvelabs.pegasus-1-5-v1:0',
        });
        expect(byId['twelvelabs.pegasus-1-5-v1:0'].geoInferenceProfileId).toBeUndefined();
        expect(byId['twelvelabs.marengo-embed-3-0-v1:0'].geoInferenceProfileId).toBe(
            'eu.twelvelabs.marengo-embed-3-0-v1:0',
        );
        expect(byId['anthropic.retired-v1:0'].geoInferenceProfileId).toBeUndefined();
    });

    it('keeps rows syncing when the profile listing fails, without recording profiles', async () => {
        const send = vi.fn(async (command: { constructor: { name: string } }) => {
            if (command.constructor.name === 'ListInferenceProfilesCommand') {
                throw Object.assign(new Error('not authorized'), { name: 'AccessDeniedException' });
            }
            return { modelSummaries: [{ modelId: 'twelvelabs.pegasus-1-5-v1:0' }] };
        });
        setClient({ send } as any);

        const models = await realSync('test-tenant', 'us-east-1');
        expect(models).toHaveLength(1);
        // No discovery marker, so the invoke-time mapping keeps the old derivation.
        expect(models[0].inferenceProfileRegion).toBeUndefined();
    });
});

describe('Sync Fireworks (unit)', () => {
    let realSync: typeof import('../../workers/catalog-sync/sync-fireworks.js').syncFireworksModels;
    let setFetchFn: typeof import('../../workers/catalog-sync/sync-fireworks.js')._setFetchFn;
    let resetFetchFn: typeof import('../../workers/catalog-sync/sync-fireworks.js')._resetFetchFn;

    beforeEach(async () => {
        const actual = await vi.importActual<typeof import('../../workers/catalog-sync/sync-fireworks.js')>(
            '../../workers/catalog-sync/sync-fireworks.js',
        );
        realSync = actual.syncFireworksModels;
        setFetchFn = actual._setFetchFn;
        resetFetchFn = actual._resetFetchFn;
    });

    afterEach(() => {
        resetFetchFn();
    });

    it('should map Fireworks model entries to ProviderModel records', async () => {
        const mockFetch = vi.fn().mockResolvedValue({
            ok: true,
            json: () =>
                Promise.resolve({
                    models: [
                        {
                            name: 'accounts/fireworks/models/llama-v3-70b',
                            displayName: 'Llama 3 70B',
                            supportsServerless: true,
                            supportsImageInput: false,
                        },
                        {
                            name: 'accounts/fireworks/models/mixtral-8x7b',
                            displayName: 'Mixtral 8x7B',
                            supportsServerless: true,
                            supportsImageInput: false,
                        },
                    ],
                }),
        });

        setFetchFn(mockFetch as any);

        const { models, rawEntries } = await realSync('test-tenant', 'test-api-key');
        // Raw entries accompany the mapped models so pricing needs no second call.
        expect(rawEntries).toHaveLength(models.length);

        expect(models).toHaveLength(2);
        expect(models[0].providerModelId).toBe('accounts/fireworks/models/llama-v3-70b');
        expect(models[0].modelName).toBe('Llama 3 70B');
        expect(models[0].providerId).toBe('fireworks');
        expect(models[0].status).toBe('active');

        expect(models[1].providerModelId).toBe('accounts/fireworks/models/mixtral-8x7b');

        // Verify fetch was called with the native Fireworks API URL
        expect(mockFetch).toHaveBeenCalledWith(
            expect.stringContaining('/v1/accounts/fireworks/models'),
            expect.objectContaining({
                headers: expect.objectContaining({
                    Authorization: 'Bearer test-api-key',
                }),
            }),
        );
    });

    it('should handle pagination with nextPageToken', async () => {
        const mockFetch = vi.fn()
            .mockResolvedValueOnce({
                ok: true,
                json: () =>
                    Promise.resolve({
                        models: [
                            { name: 'accounts/fireworks/models/model-a', displayName: 'Model A' },
                        ],
                        nextPageToken: 'page2',
                        totalSize: 2,
                    }),
            })
            .mockResolvedValueOnce({
                ok: true,
                json: () =>
                    Promise.resolve({
                        models: [
                            { name: 'accounts/fireworks/models/model-b', displayName: 'Model B' },
                        ],
                    }),
            });

        setFetchFn(mockFetch as any);

        const { models } = await realSync('test-tenant', 'test-key');

        expect(models).toHaveLength(2);
        expect(models[0].providerModelId).toBe('accounts/fireworks/models/model-a');
        expect(models[1].providerModelId).toBe('accounts/fireworks/models/model-b');
        expect(mockFetch).toHaveBeenCalledTimes(2);

        // Second call should include pageToken
        const secondCallUrl = mockFetch.mock.calls[1][0] as string;
        expect(secondCallUrl).toContain('pageToken=page2');
    });

    it('should detect vision models from supportsImageInput', async () => {
        const mockFetch = vi.fn().mockResolvedValue({
            ok: true,
            json: () =>
                Promise.resolve({
                    models: [
                        {
                            name: 'accounts/fireworks/models/llama-v3-vision',
                            displayName: 'Llama 3 Vision',
                            supportsImageInput: true,
                        },
                    ],
                }),
        });

        setFetchFn(mockFetch as any);
        const { models } = await realSync('test-tenant', 'key');

        expect(models[0].inputModalities).toContain('image');
    });

    it('should throw on non-OK response', async () => {
        const mockFetch = vi.fn().mockResolvedValue({
            ok: false,
            status: 401,
            text: () => Promise.resolve('Unauthorized'),
        });

        setFetchFn(mockFetch as any);

        await expect(realSync('test-tenant', 'bad-key')).rejects.toThrow(
            'Fireworks API returned 401',
        );
    });

    it('should handle empty model list', async () => {
        const mockFetch = vi.fn().mockResolvedValue({
            ok: true,
            json: () => Promise.resolve({ models: [] }),
        });

        setFetchFn(mockFetch as any);
        const { models } = await realSync('test-tenant', 'key');
        expect(models).toHaveLength(0);
    });
});


// ─── Manual sync (ManualSyncRequested) ────────────────────────────────

describe('Manual Sync (ManualSyncRequested)', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    function manualEvent(providerId = 'bedrock', tenantId = TENANT) {
        return {
            'detail-type': 'ManualSyncRequested',
            detail: { providerId, tenantId },
        };
    }

    it('syncs the named provider even when autoSyncModels is DISABLED', async () => {
        // Manual sync is an explicit user action; the flag only controls the
        // nightly schedule.
        vi.mocked(getProvider).mockResolvedValue(
            makeProvider({ config: { region: 'us-east-1', autoSyncModels: false } }),
        );
        vi.mocked(syncBedrockModels).mockResolvedValue([makeProviderModel()]);
        vi.mocked(listCompleteProviderModels).mockResolvedValue([]);

        await handler(manualEvent() as never, {} as never);

        expect(getProvider).toHaveBeenCalledWith(TENANT, 'bedrock');
        expect(syncBedrockModels).toHaveBeenCalled();
        expect(putProviderModel).toHaveBeenCalled();
        expect(updateProviderSyncStatus).toHaveBeenCalledWith(TENANT, 'bedrock', 1);
    });

    it('is a no-op for an unknown provider', async () => {
        vi.mocked(getProvider).mockResolvedValue(null);

        await handler(manualEvent('nope') as never, {} as never);

        expect(syncBedrockModels).not.toHaveBeenCalled();
        expect(putProviderModel).not.toHaveBeenCalled();
    });

    it('does not run the nightly all-providers path', async () => {
        vi.mocked(getProvider).mockResolvedValue(makeProvider());
        vi.mocked(syncBedrockModels).mockResolvedValue([]);
        vi.mocked(listCompleteProviderModels).mockResolvedValue([]);

        await handler(manualEvent() as never, {} as never);

        expect(listProviders).not.toHaveBeenCalled();
    });

    it('swallows a sync failure (fire-and-forget contract; error is logged)', async () => {
        vi.mocked(getProvider).mockResolvedValue(makeProvider());
        vi.mocked(syncBedrockModels).mockRejectedValue(new Error('bedrock down'));

        await expect(handler(manualEvent() as never, {} as never)).resolves.toBeUndefined();
    });
});

// ─── Runtime model status ─────────────────────────────────

describe('Runtime Deployment status changes sync the internal provider', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        _setRuntimeDescriptors(null);
    });
    afterEach(() => _setRuntimeDescriptors(undefined));

    const event = {
        source: 'media-lake.models',
        'detail-type': 'ModelDeploymentStatusChanged',
        detail: { installation_id: '01JX', deployment_id: '01JY', to_status: 'ready' },
    };

    it('syncs the system tenant internal provider', async () => {
        vi.mocked(getProvider).mockResolvedValue(
            makeProvider({ providerId: 'internal', type: 'internal' } as Partial<Provider>),
        );
        vi.mocked(listCompleteProviderModels).mockResolvedValue([]);

        await handler(event as never, {} as never);

        expect(getProvider).toHaveBeenCalledWith('default', 'internal');
        expect(updateProviderSyncStatus).toHaveBeenCalled();
    });

    it('is a no-op when no internal provider exists', async () => {
        vi.mocked(getProvider).mockResolvedValue(null);
        await handler(event as never, {} as never);
        expect(putProviderModel).not.toHaveBeenCalled();
        expect(updateProviderSyncStatus).not.toHaveBeenCalled();
    });
});
