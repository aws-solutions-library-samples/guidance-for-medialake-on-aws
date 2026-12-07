import { describe, expect, it } from 'vitest';
import { distinctAssetCount } from '../assetCount';

describe('distinctAssetCount — the header and the Assets section show one number', () => {
  it('counts assets that matched only through a moment (test deployment: "0 assets" beside 3 cards)', () => {
    expect(
      distinctAssetCount(
        { byDocumentKind: { segment: 4 }, assetsByChannel: { asset: 0, segment: 3, entity: 0 } },
        3
      )
    ).toBe(3);
  });

  it('prefers the server total when it sends one', () => {
    expect(distinctAssetCount({ assets: 9, assetsByChannel: { segment: 3 } }, 3)).toBe(9);
  });

  it('never sums lanes, which would double-count an asset matching in two', () => {
    expect(distinctAssetCount({ assetsByChannel: { asset: 5, segment: 4 } }, 5)).toBe(5);
  });

  it('falls back to the rows on the page when nothing was aggregated', () => {
    expect(distinctAssetCount({}, 7)).toBe(7);
    expect(distinctAssetCount(undefined, 0)).toBe(0);
  });
});
