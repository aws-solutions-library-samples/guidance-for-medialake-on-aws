import { describe, expect, it } from 'vitest';
import { hydrationTarget, mapAssetResult, mapEntityResult } from '../hydration';
import type { AssetResolveResult, EntityBatchResult } from '../../types';

const asset = (over: Partial<NonNullable<AssetResolveResult['asset']>> = {}) => ({
  id: 'a-1',
  kind: 'asset',
  title: 'Clip',
  type: 'video',
  status: 'active',
  trashed: false,
  thumbnailPath: '/media/a-1.jpg',
  ...over,
});

const resolved = (over: Partial<AssetResolveResult> = {}): AssetResolveResult => ({
  ref: { kind: 'asset', assetId: 'a-1' },
  decision: 'resolved',
  result: 'found',
  asset: asset(),
  ...over,
});

describe('mapAssetResult', () => {
  it('found carries the display summary', () => {
    expect(mapAssetResult(resolved())).toEqual({
      state: 'found',
      summary: {
        kind: 'asset',
        id: 'a-1',
        title: 'Clip',
        assetType: 'video',
        status: 'active',
        thumbnailPath: '/media/a-1.jpg',
        proxyPath: undefined,
        durationSeconds: undefined,
      },
    });
  });

  it('a found asset in the trash is `trashed`, and keeps its summary', () => {
    const item = mapAssetResult(resolved({ asset: asset({ trashed: true }) }));
    expect(item?.state).toBe('trashed');
    expect(item?.summary?.kind).toBe('asset');
  });

  it('no_match is not_found, with no summary', () => {
    expect(
      mapAssetResult({ ref: {}, decision: 'no_match', result: 'not_found', asset: undefined })
    ).toEqual({ state: 'not_found' });
  });

  it('denied is no_access and exposes nothing', () => {
    const item = mapAssetResult({ ref: {}, decision: 'denied', result: 'no_access' });
    expect(item).toEqual({ state: 'no_access' });
  });

  it('an invalid ref is reported as not_found', () => {
    expect(mapAssetResult({ ref: {}, decision: 'invalid' })).toEqual({ state: 'not_found' });
  });

  it('a per-item server error is NOT an answer about the asset', () => {
    expect(mapAssetResult({ ref: {}, decision: 'error' })).toBeNull();
  });

  it('a resolved decision without a display projection is not_found', () => {
    expect(mapAssetResult(resolved({ asset: undefined }))).toEqual({ state: 'not_found' });
  });
});

describe('mapEntityResult', () => {
  const found = (over: Partial<EntityBatchResult> = {}): EntityBatchResult => ({
    entityId: 'e-1',
    result: 'found',
    entityTypeId: 'person',
    name: 'Ada',
    status: 'active',
    trashed: false,
    thumbnail: '/t.jpg',
    thumbnailAssetType: 'image',
    ...over,
  });

  it('found carries the entity summary', () => {
    expect(mapEntityResult(found())).toEqual({
      state: 'found',
      summary: {
        kind: 'entity',
        id: 'e-1',
        entityTypeId: 'person',
        name: 'Ada',
        status: 'active',
        thumbnail: '/t.jpg',
        thumbnailAssetType: 'image',
        mergedInto: null,
      },
    });
  });

  it('a trashed entity is `trashed`', () => {
    expect(mapEntityResult(found({ trashed: true })).state).toBe('trashed');
  });

  it('maps not_found and no_access without a summary', () => {
    expect(mapEntityResult({ entityId: 'e', result: 'not_found' })).toEqual({ state: 'not_found' });
    expect(mapEntityResult({ entityId: 'e', result: 'no_access' })).toEqual({ state: 'no_access' });
  });
});

describe('hydrationTarget', () => {
  it('a segment hydrates its owning asset', () => {
    expect(
      hydrationTarget({ refKey: 'ASEG#a-1#T#0#1', kind: 'asset_segment', refId: 'a-1' })
    ).toEqual({
      kind: 'asset',
      id: 'a-1',
    });
  });

  it('an entity hydrates through the entities service', () => {
    expect(hydrationTarget({ refKey: 'ENTITY#e-1', kind: 'entity', refId: 'e-1' })).toEqual({
      kind: 'entity',
      id: 'e-1',
    });
  });
});
