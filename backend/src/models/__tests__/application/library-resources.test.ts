/**
 * Reference libraries: prepare creates, registers and switches;
 * a failed re-prepare keeps the previous resource; item changes mark stale; a purge
 * deletes and deregisters prepared resources and never touches an attached one; a run
 * is told to prepare first when nothing is ready.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const rows = new Map<string, Record<string, unknown>>();
const key = (c: string, p: string) => `${c}#${p}`;

vi.mock('../../infra/prepared-resource-repository.js', () => ({
    getPreparedResource: vi.fn(async (_t: string, c: string, p: string) => rows.get(key(c, p)) ?? null),
    listPreparedResources: vi.fn(async (_t: string, c: string) =>
        [...rows.values()].filter((r) => r.collectionId === c),
    ),
    putPreparedResource: vi.fn(async (r: Record<string, unknown>) => {
        rows.set(key(String(r.collectionId), String(r.providerId)), r);
    }),
    deletePreparedResource: vi.fn(async (_t: string, c: string, p: string) => {
        rows.delete(key(c, p));
    }),
}));

const registered: unknown[] = [];
const deregistered: unknown[] = [];
vi.mock('../../infra/runtime-registry.js', () => ({
    registerRuntimeResource: vi.fn(async (r: unknown) => {
        registered.push(r);
    }),
    deregisterRuntimeResource: vi.fn(async (...a: unknown[]) => {
        deregistered.push(a);
    }),
}));

const collection = { collectionId: 'c-1', name: 'Narrators', collectionTypeId: 'voice', deleted: false };
const mockGetCollection = vi.fn();
const mockListItems = vi.fn();
vi.mock('../../infra/collections-client.js', () => ({
    getLibraryCollection: (...a: unknown[]) => mockGetCollection(...a),
    listLibraryItems: (...a: unknown[]) => mockListItems(...a),
}));

vi.mock('../../infra/asset-resolver.js', () => ({
    resolveAssetUrl: vi.fn(async ({ assetId }: { assetId: string }) => `https://signed/${assetId}`),
}));
vi.mock('../../infra/catalog-repository.js', () => ({
    getProvider: vi.fn(async () => ({ providerId: 'elevenlabs', credentialRef: 'int-1' })),
}));
vi.mock('../../infra/integration-client.js', () => ({
    getIntegration: vi.fn(async () => ({ secretArn: 'arn:secret' })),
    getSecretValue: vi.fn(async () => ({ apiKey: 'xi' })),
}));
const mockCreate = vi.fn();
const mockDelete = vi.fn();
vi.mock('../../infra/library-resource-adapter.js', () => ({
    LIBRARY_PROVIDERS: { voice: ['elevenlabs'], character: ['higgsfield'], style: ['higgsfield'] },
    createLibraryResource: (...a: unknown[]) => mockCreate(...a),
    deleteLibraryResource: (...a: unknown[]) => mockDelete(...a),
    LibraryResourceError: class extends Error {},
}));
const published: unknown[] = [];
vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: vi.fn(async (e: unknown) => {
        published.push(e);
    }),
}));
vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        warn = vi.fn();
        error = vi.fn();
        info = vi.fn();
    },
}));

const lib = await import('../../application/library-resources.js');
const ctx = { tenantId: 't-1', onBehalfOf: { userId: 'u-1', permissions: [] } };

beforeEach(() => {
    rows.clear();
    registered.length = 0;
    deregistered.length = 0;
    published.length = 0;
    vi.clearAllMocks();
    mockGetCollection.mockResolvedValue(collection);
    mockListItems.mockResolvedValue([{ assetId: 'a-2' }, { assetId: 'a-1' }]);
    mockCreate.mockResolvedValue('voice-new');
    mockDelete.mockResolvedValue(true);
});

describe('requestPrepare', () => {
    it('writes preparing and publishes LibraryPrepareRequested', async () => {
        const row = await lib.requestPrepare({ collectionId: 'c-1', providerId: 'elevenlabs', ctx, requestedBy: 'u-1' });
        expect(row.status).toBe('preparing');
        expect(mockGetCollection).toHaveBeenCalledWith('c-1', ctx);
        expect(published[0]).toMatchObject({ detailType: 'LibraryPrepareRequested', collectionId: 'c-1', providerId: 'elevenlabs' });
    });

    it('refuses a provider that holds no resource of the library kind, and a non-library collection', async () => {
        await expect(lib.requestPrepare({ collectionId: 'c-1', providerId: 'higgsfield', ctx, requestedBy: 'u' })).rejects.toThrow(
            /voice library can be prepared for elevenlabs/,
        );
        mockGetCollection.mockResolvedValue({ ...collection, collectionTypeId: 'default' });
        await expect(lib.requestPrepare({ collectionId: 'c-1', providerId: 'elevenlabs', ctx, requestedBy: 'u' })).rejects.toThrow(
            /not a voice, character or style library/,
        );
        expect(rows.size).toBe(0);
    });
});

describe('runPrepare', () => {
    it('creates from the samples, registers with the secret, writes ready with the items digest', async () => {
        await lib.requestPrepare({ collectionId: 'c-1', providerId: 'elevenlabs', ctx, requestedBy: 'u-1' });
        const row = await lib.runPrepare({ tenantId: 't-1', collectionId: 'c-1', providerId: 'elevenlabs' });
        expect(row.status).toBe('ready');
        expect(row.resourceId).toBe('voice-new');
        expect(row.assetsDigest).toBe(lib.assetsDigest(['a-1', 'a-2']));
        expect(mockCreate).toHaveBeenCalledWith(
            expect.objectContaining({
                provider: 'elevenlabs',
                kind: 'voice',
                name: 'Narrators',
                samples: [
                    { assetId: 'a-2', url: 'https://signed/a-2' },
                    { assetId: 'a-1', url: 'https://signed/a-1' },
                ],
            }),
        );
        expect(registered[0]).toMatchObject({
            resourceType: 'elevenlabs_voice',
            physicalId: 'voice-new',
            parentEntityId: 'c-1',
            extra: { secret_arn: 'arn:secret' },
        });
    });

    it('re-prepare creates the new resource, switches, then deletes and deregisters the old', async () => {
        rows.set(key('c-1', 'elevenlabs'), {
            tenantId: 't-1', collectionId: 'c-1', providerId: 'elevenlabs', kind: 'voice', status: 'stale',
            resourceId: 'voice-old', attached: false, createdAt: 'x', updatedAt: 'x',
        });
        const row = await lib.runPrepare({ tenantId: 't-1', collectionId: 'c-1', providerId: 'elevenlabs' });
        expect(row.resourceId).toBe('voice-new');
        expect(mockDelete).toHaveBeenCalledWith('elevenlabs', 'voice-old', expect.anything());
        expect(deregistered).toEqual([['t-1', 'elevenlabs_voice', 'voice-old']]);
    });

    it('a failed re-prepare keeps the previous resource usable and records the error', async () => {
        rows.set(key('c-1', 'elevenlabs'), {
            tenantId: 't-1', collectionId: 'c-1', providerId: 'elevenlabs', kind: 'voice', status: 'preparing',
            resourceId: 'voice-old', attached: false, createdAt: 'x', updatedAt: 'x',
        });
        mockCreate.mockRejectedValue(new Error('quota exceeded'));
        const row = await lib.runPrepare({ tenantId: 't-1', collectionId: 'c-1', providerId: 'elevenlabs' });
        expect(row.status).toBe('failed');
        expect(row.resourceId).toBe('voice-old');
        expect(row.error).toMatch(/quota exceeded/);
        expect(mockDelete).not.toHaveBeenCalled();
    });
});

describe('stale and purge', () => {
    beforeEach(() => {
        rows.set(key('c-1', 'elevenlabs'), {
            tenantId: 't-1', collectionId: 'c-1', providerId: 'elevenlabs', kind: 'voice', status: 'ready',
            resourceId: 'voice-1', attached: false, createdAt: 'x', updatedAt: 'x',
        });
        rows.set(key('c-1', 'higgsfield'), {
            tenantId: 't-1', collectionId: 'c-1', providerId: 'higgsfield', kind: 'voice', status: 'ready',
            resourceId: 'hand-attached', attached: true, createdAt: 'x', updatedAt: 'x',
        });
    });

    it('marks prepared resources stale, never attached ones; runs keep the resource id', async () => {
        expect(await lib.markStale('t-1', 'c-1')).toBe(1);
        expect(rows.get(key('c-1', 'elevenlabs'))).toMatchObject({ status: 'stale', resourceId: 'voice-1' });
        expect(rows.get(key('c-1', 'higgsfield'))).toMatchObject({ status: 'ready' });
    });

    it('a purge deletes and deregisters prepared resources and drops attached rows untouched', async () => {
        const result = await lib.deleteCollectionResources('t-1', 'c-1');
        expect(result).toEqual({ deleted: 1, failed: 0 });
        expect(mockDelete).toHaveBeenCalledTimes(1);
        expect(mockDelete).toHaveBeenCalledWith('elevenlabs', 'voice-1', expect.anything());
        expect(deregistered).toEqual([['t-1', 'elevenlabs_voice', 'voice-1']]);
        expect(rows.size).toBe(0);
    });

    it('a provider refusal leaves the row and registration for the teardown sweeper', async () => {
        mockDelete.mockRejectedValue(new Error('503'));
        const result = await lib.deleteCollectionResources('t-1', 'c-1');
        expect(result).toEqual({ deleted: 0, failed: 1 });
        expect(rows.has(key('c-1', 'elevenlabs'))).toBe(true);
        expect(deregistered).toEqual([]);
    });
});

describe('resolveLibraryResource', () => {
    it('answers the prepared id, or "prepare first" with the last failure, or nothing for a non-holding provider', async () => {
        expect(await lib.resolveLibraryResource({ collectionId: 'c-1', providerId: 'elevenlabs', ctx })).toEqual({
            missing: "Prepare the voice 'Narrators' for elevenlabs first",
        });
        rows.set(key('c-1', 'elevenlabs'), {
            tenantId: 't-1', collectionId: 'c-1', providerId: 'elevenlabs', kind: 'voice', status: 'failed',
            resourceId: null, error: 'quota', attached: false, createdAt: 'x', updatedAt: 'x',
        });
        expect(await lib.resolveLibraryResource({ collectionId: 'c-1', providerId: 'elevenlabs', ctx })).toEqual({
            missing: "Prepare the voice 'Narrators' for elevenlabs first (last attempt failed: quota)",
        });
        rows.set(key('c-1', 'elevenlabs'), {
            tenantId: 't-1', collectionId: 'c-1', providerId: 'elevenlabs', kind: 'voice', status: 'stale',
            resourceId: 'voice-1', attached: false, createdAt: 'x', updatedAt: 'x',
        });
        expect(await lib.resolveLibraryResource({ collectionId: 'c-1', providerId: 'elevenlabs', ctx })).toEqual({ resourceId: 'voice-1' });
        expect(await lib.resolveLibraryResource({ collectionId: 'c-1', providerId: 'bedrock', ctx })).toEqual({ missing: '' });
    });

    it('a deleted collection fails the run with the entry named', async () => {
        mockGetCollection.mockResolvedValue({ ...collection, deleted: true });
        expect(await lib.resolveLibraryResource({ collectionId: 'c-1', providerId: 'elevenlabs', ctx })).toEqual({
            missing: "Reference library 'Narrators' has been deleted",
        });
    });
});
