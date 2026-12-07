import { describe, expect, it } from 'vitest';

import { toSegmentCardData } from '../components/ContentResultList';
import type { MomentSearchItem } from '../types';

describe('toSegmentCardData — owning asset facts', () => {
  it('builds asset card data from the facts the search route attached', () => {
    const item = {
      documentKind: 'segment',
      docId: 'seg-1',
      assetId: 'a1',
      assetTitle: 'clip.mp4',
      assetType: 'video',
      startMs: 0,
      endMs: 1000,
      owningAsset: {
        assetId: 'a1',
        title: 'clip.mp4',
        assetType: 'video',
        createdAt: '2026-10-23T00:00:00Z',
        representations: [
          { purposes: ['source/original'], sizeBytes: 2048 },
          { purposes: ['proxy/viewing'], technical: { resolution: { width: 640, height: 360 } } },
        ],
      },
    } as unknown as MomentSearchItem;
    const card = toSegmentCardData(item, 'row-1');
    expect(card.asset?.sizeBytes).toBe(2048);
    expect(card.asset?.dimensions).toBe('640 × 360');
  });

  it('leaves the asset unset when the route attached nothing', () => {
    const item = {
      documentKind: 'segment',
      docId: 'seg-1',
      assetId: 'a1',
    } as unknown as MomentSearchItem;
    expect(toSegmentCardData(item, 'row-1').asset).toBeUndefined();
  });
});
