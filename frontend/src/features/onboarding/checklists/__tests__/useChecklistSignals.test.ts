/**
 * "Bring in media" counts real media only — sample records never tick it.
 */

import { describe, expect, it, vi } from 'vitest';
import { SAMPLE_TAG } from '../../api/sampleData';
import { countRealAssets, fetchChecklistAssets } from '../useChecklistSignals';

describe('countRealAssets', () => {
  it('ignores sample records by recorded id', () => {
    expect(countRealAssets([{ assetId: 's1' }, { assetId: 's2' }], ['s1', 's2'])).toBe(0);
  });

  it("ignores another admin's sample set by its tag", () => {
    expect(countRealAssets([{ assetId: 'x', tags: [SAMPLE_TAG] }], [])).toBe(0);
  });

  it('counts real assets alongside sample ones', () => {
    const items = [
      { assetId: 's1', tags: [SAMPLE_TAG] },
      { assetId: 'r1', tags: ['campaign'] },
      { assetId: 'r2' },
    ];
    expect(countRealAssets(items, ['s1'])).toBe(2);
  });

  it('treats an empty or missing page as none', () => {
    expect(countRealAssets([], [])).toBe(0);
    expect(countRealAssets(undefined, [])).toBe(0);
  });
});

describe('fetchChecklistAssets', () => {
  it('asks search for one small page of assets, never the removed GET /assets', async () => {
    const post = vi.fn(async () => ({
      data: {
        items: [
          { documentKind: 'asset', assetId: 'a1', tags: [] },
          { documentKind: 'moment', assetId: 'a1' },
          { documentKind: 'asset', assetId: 'a2', tags: [SAMPLE_TAG] },
        ],
      },
    }));
    const items = await fetchChecklistAssets(post as never);
    expect(post).toHaveBeenCalledWith('search', { pageSize: 20, types: ['asset'] });
    // Moments are not media to count; sample data is filtered by countRealAssets.
    expect(items.map((i) => i.assetId)).toEqual(['a1', 'a2']);
    expect(countRealAssets(items, [])).toBe(1);
  });

  it('treats an empty answer as no media', async () => {
    const post = vi.fn(async () => ({ data: {} }));
    expect(await fetchChecklistAssets(post as never)).toEqual([]);
  });
});
