/**
 * transformSearchResultToCardData — size / dimensions / duration from a hit's projected
 * `metadata.technical`, which the assets page requests through `fields`.
 */
import { describe, expect, it } from 'vitest';
import { transformSearchResultToCardData } from '@/features/assets/utils/transformAsset';
import type { AssetSearchItem } from '@/features/search/types';

function hit(metadata?: AssetSearchItem['metadata']): AssetSearchItem {
  return {
    documentKind: 'asset',
    assetId: 'a-1',
    docId: 't:a-1',
    title: 'Clip',
    assetType: 'video',
    createdAt: '2026-10-01T00:00:00Z',
    ...(metadata ? { metadata } : {}),
  };
}

describe('transformSearchResultToCardData — technical fields', () => {
  it('derives size, dimensions and duration when the hit carries them', () => {
    const card = transformSearchResultToCardData(
      hit({
        technical: {
          general: { durationSeconds: 65, fileSizeBytes: 2048 },
          video: { width: 1920, height: 1080 },
        },
      })
    );
    expect(card.sizeBytes).toBe(2048);
    expect(card.fileSize).toBeTruthy();
    expect(card.dimensions).toBe('1920 × 1080');
    expect(card.duration).toBeTruthy();
  });

  it('reads the first track when the index returns a flattened track list', () => {
    const card = transformSearchResultToCardData(
      hit({ technical: { video: [{ width: 640, height: 360, durationSeconds: 4 }, { width: 1 }] } })
    );
    expect(card.dimensions).toBe('640 × 360');
    expect(card.duration).toBeTruthy();
  });

  it('omits rather than zero-fills when nothing was returned', () => {
    const card = transformSearchResultToCardData(hit());
    expect(card.fileSize).toBeUndefined();
    expect(card.sizeBytes).toBeUndefined();
    expect(card.dimensions).toBeUndefined();
    expect(card.duration).toBeUndefined();
  });

  it('ignores zero and partial values', () => {
    const card = transformSearchResultToCardData(
      hit({
        technical: { general: { fileSizeBytes: 0, durationSeconds: 0 }, video: { width: 10 } },
      })
    );
    expect(card.fileSize).toBeUndefined();
    expect(card.duration).toBeUndefined();
    expect(card.dimensions).toBeUndefined();
  });

  it('falls back to the representations when the media-info metadata is absent', () => {
    const card = transformSearchResultToCardData({
      ...hit(),
      representations: [
        {
          purposes: ['source/original'],
          sizeBytes: 10_068_879_091,
          technical: { fileSizeBytes: 10_068_879_091 },
        },
        {
          purposes: ['proxy/viewing'],
          sizeBytes: 759_372_366,
          technical: { durationSeconds: 2705.8, resolution: { width: 1920, height: 1080 } },
        },
        {
          purposes: ['proxy/audio'],
          sizeBytes: 43_294_124,
          technical: { durationSeconds: 2705.8 },
        },
      ],
    });
    // Size is the ORIGINAL's, never a proxy's; picture and length come from the viewing proxy.
    expect(card.sizeBytes).toBe(10_068_879_091);
    expect(card.dimensions).toBe('1920 × 1080');
    expect(card.duration).toBeTruthy();
  });

  it('prefers the media-info metadata over the representations', () => {
    const card = transformSearchResultToCardData({
      ...hit({ technical: { general: { fileSizeBytes: 5 }, video: { width: 640, height: 360 } } }),
      representations: [
        { purposes: ['source/original'], sizeBytes: 99 },
        { purposes: ['proxy/viewing'], technical: { resolution: { width: 1920, height: 1080 } } },
      ],
    });
    expect(card.sizeBytes).toBe(5);
    expect(card.dimensions).toBe('640 × 360');
  });
});

describe('transformSearchResultToCardData — upload in progress', () => {
  it('carries the storage status, which drives the Uploading chip', () => {
    const card = transformSearchResultToCardData({
      docId: 'default:ast_1',
      documentKind: 'asset',
      assetId: 'ast_1',
      title: 'clip.mp4',
      assetType: 'video',
      status: 'active',
      effectiveStorageStatus: 'receiving',
    } as AssetSearchItem);
    expect(card.status).toBe('active');
    expect(card.storageStatus).toBe('receiving');
  });

  it('leaves it absent when the hit has none', () => {
    const card = transformSearchResultToCardData({
      docId: 'default:ast_2',
      documentKind: 'asset',
      assetId: 'ast_2',
    } as AssetSearchItem);
    expect(card.storageStatus).toBeUndefined();
  });
});
