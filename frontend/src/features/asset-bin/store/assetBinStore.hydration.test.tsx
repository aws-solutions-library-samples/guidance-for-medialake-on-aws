import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const STORAGE_KEY = 'medialake-bin-items';

const assetItem = {
  ref: { kind: 'asset', assetId: 'asset-1' },
  refKey: 'ASSET#asset-1',
  display: { name: 'Example asset', type: 'image' as const },
  addedAt: 10,
};
const segmentItem = {
  ref: {
    kind: 'asset_segment',
    assetId: 'asset-1',
    extent: {
      kind: 'time_range',
      timeRange: { start_time: { value: 1500, rate: 1000 }, duration: { value: 2500, rate: 1000 } },
    },
  },
  refKey: 'ASEG#asset-1#T#0000000001500000#0000000004000000',
  provenance: [{ namespace: 'audio.speaker-turns', version: 3, rowId: 'row-9' }],
  display: { name: 'Example asset', type: 'video' as const, lane: 'audio.speaker-turns' },
  addedAt: 11,
};
const scopedKey = 'v2:user-1:tenant-1';

async function loadStore(stored?: unknown) {
  vi.resetModules();
  localStorage.clear();
  if (stored !== undefined) {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(stored));
  }
  return import('./assetBinStore');
}

describe('asset bin hydration (items keyed by refKey)', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('keeps validated persisted data hidden until matching user and tenant handoff', async () => {
    const store = await loadStore({
      state: {
        profiles: {
          [scopedKey]: { items: [assetItem, segmentItem], favoriteCollections: [] },
        },
      },
      version: 0,
    });
    const { result } = renderHook(() => ({
      items: store.useAssetBinItems(),
      profileId: store.useAssetBinProfileId(),
      actions: store.useAssetBinActions(),
    }));

    expect(result.current.items).toEqual([]);
    expect(result.current.profileId).toBeNull();

    act(() => result.current.actions.setProfileId('user-1', 'tenant-1'));
    expect(result.current.items).toEqual([assetItem, segmentItem]);

    act(() => result.current.actions.setProfileId('user-1', 'tenant-2'));
    expect(result.current.items).toEqual([]);
  });

  it('loads a profile saved with the old browser run list, and drops the list on save', async () => {
    const store = await loadStore({
      state: {
        profiles: {
          [scopedKey]: {
            items: [assetItem],
            favoriteCollections: [],
            recentRunGroups: [
              { runGroupId: 'rg-old', pipelineId: 'p', pipelineName: 'X', totalSubjects: 1 },
            ],
          },
        },
      },
      version: 0,
    });
    const { result } = renderHook(() => ({
      items: store.useAssetBinItems(),
      actions: store.useAssetBinActions(),
    }));
    act(() => result.current.actions.setProfileId('user-1', 'tenant-1'));
    expect(result.current.items).toEqual([assetItem]);
    act(() => result.current.actions.removeItem(assetItem.refKey));
    expect(localStorage.getItem(STORAGE_KEY)).not.toContain('rg-old');
  });

  it.each([
    null,
    [],
    'legacy',
    // The asset-only store's shape under a v1 profile key: discarded, never migrated.
    {
      state: {
        profiles: {
          'v1:user-1:tenant-1': {
            assets: [{ id: 'asset-1', name: 'x', type: 'image', addedAt: 1 }],
            favoriteCollections: [],
          },
        },
      },
      version: 0,
    },
    {
      state: { profiles: { 'user-1': { items: [assetItem], favoriteCollections: [] } } },
      version: 0,
    },
    { state: { profiles: { [scopedKey]: { items: [{}], favoriteCollections: [] } } }, version: 0 },
    { state: { profiles: { [scopedKey]: { items: [], favoriteCollections: [{}] } } }, version: 0 },
    // A stored key that does not derive from its ref is a tampered or stale row.
    {
      state: {
        profiles: {
          [scopedKey]: {
            items: [{ ...assetItem, refKey: 'ASSET#someone-else' }],
            favoriteCollections: [],
          },
        },
      },
      version: 0,
    },
    // A segment whose extent does not parse.
    {
      state: {
        profiles: {
          [scopedKey]: {
            items: [
              {
                ...segmentItem,
                ref: { kind: 'asset_segment', assetId: 'asset-1', extent: { kind: 'time_range' } },
              },
            ],
            favoriteCollections: [],
          },
        },
      },
      version: 0,
    },
  ])('discards malformed and legacy persisted shapes', async (stored) => {
    const store = await loadStore(stored);
    const { result } = renderHook(() => ({
      items: store.useAssetBinItems(),
      actions: store.useAssetBinActions(),
    }));

    act(() => result.current.actions.setProfileId('user-1', 'tenant-1'));
    expect(result.current.items).toEqual([]);
  });

  it('persists additions only under the authenticated user and tenant scope', async () => {
    const store = await loadStore();
    const { result } = renderHook(() => store.useAssetBinActions());

    act(() => {
      result.current.setProfileId('user-1', 'tenant-1');
      result.current.addItem({ ref: assetItem.ref as never, display: assetItem.display });
    });

    const stored = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}') as {
      state?: { profiles?: Record<string, { items: Array<{ refKey: string }> }> };
    };
    expect(stored.state?.profiles?.[scopedKey]?.items).toHaveLength(1);
    expect(stored.state?.profiles?.[scopedKey]?.items[0]?.refKey).toBe('ASSET#asset-1');
    expect(Object.keys(stored.state?.profiles ?? {})).toEqual([scopedKey]);
  });

  it('keys items by reference: an asset and a segment of it are two items, a repeat is one', async () => {
    const store = await loadStore();
    const { result } = renderHook(() => ({
      items: store.useAssetBinItems(),
      actions: store.useAssetBinActions(),
      assetInBin: store.useIsAssetInBin('asset-1'),
      segmentInBin: store.useIsInBin(segmentItem.refKey),
    }));

    act(() => {
      result.current.actions.setProfileId('user-1', 'tenant-1');
      result.current.actions.addItem({ ref: assetItem.ref as never, display: assetItem.display });
      result.current.actions.addItem({
        ref: segmentItem.ref as never,
        provenance: segmentItem.provenance,
        display: segmentItem.display,
      });
      result.current.actions.addItem({ ref: assetItem.ref as never, display: assetItem.display });
    });
    expect(result.current.items.map((i) => i.refKey)).toEqual([
      'ASSET#asset-1',
      segmentItem.refKey,
    ]);
    expect(result.current.assetInBin).toBe(true);
    expect(result.current.segmentInBin).toBe(true);
    expect(result.current.items[1]?.provenance).toEqual(segmentItem.provenance);

    act(() =>
      result.current.actions.toggleItem({ ref: assetItem.ref as never, display: assetItem.display })
    );
    expect(result.current.items.map((i) => i.refKey)).toEqual([segmentItem.refKey]);
    expect(result.current.assetInBin).toBe(false);
  });

  it('treats an asset and an entity with the same id as two items', async () => {
    const store = await loadStore();
    const { result } = renderHook(() => ({
      items: store.useAssetBinItems(),
      actions: store.useAssetBinActions(),
      assetInBin: store.useIsAssetInBin('shared'),
      entityInBin: store.useIsInBin('ENTITY#shared'),
    }));
    const asset = {
      ref: { kind: 'asset', assetId: 'shared' } as never,
      display: assetItem.display,
    };
    const entity = {
      ref: { kind: 'entity', entityId: 'shared' } as never,
      display: { name: 'Entity', type: 'other' as const, entityType: 'location' },
    };

    act(() => {
      result.current.actions.setProfileId('user-1', 'tenant-1');
      result.current.actions.addItems([asset, entity, entity]);
    });
    expect(result.current.items.map((i) => i.refKey)).toEqual(['ASSET#shared', 'ENTITY#shared']);
    expect(result.current.assetInBin).toBe(true);
    expect(result.current.entityInBin).toBe(true);

    // Removing or toggling the asset never touches the entity sharing its id.
    act(() => result.current.actions.removeItem('ASSET#shared'));
    expect(result.current.items.map((i) => i.refKey)).toEqual(['ENTITY#shared']);
    act(() => result.current.actions.toggleItem(asset));
    act(() => result.current.actions.toggleItem(asset));
    expect(result.current.items.map((i) => i.refKey)).toEqual(['ENTITY#shared']);
  });

  it('keeps a persisted entity item with its entity type through hydration', async () => {
    const entity = {
      ref: { kind: 'entity', entityId: 'e-1' },
      refKey: 'ENTITY#e-1',
      display: { name: 'Jane', type: 'other', entityType: 'person' },
      addedAt: 12,
    };
    const store = await loadStore({
      state: { profiles: { [scopedKey]: { items: [entity], favoriteCollections: [] } } },
      version: 0,
    });
    const { result } = renderHook(() => ({
      items: store.useAssetBinItems(),
      actions: store.useAssetBinActions(),
    }));
    act(() => result.current.actions.setProfileId('user-1', 'tenant-1'));
    expect(result.current.items).toEqual([entity]);
  });
});
