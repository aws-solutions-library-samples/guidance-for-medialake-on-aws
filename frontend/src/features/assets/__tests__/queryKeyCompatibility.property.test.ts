/**
 * Query Key Compatibility Property Tests
 *
 * Property-based tests using fast-check to verify that the two query key
 * factories (assetQueryKeys from the assets list feature and assetDetailKeys
 * from the asset-detail feature) produce structurally identical arrays with
 * a shared root 'assets'.
 *
 * **Query Key Compatibility**
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { assetQueryKeys } from '../api/index';
import { assetDetailKeys } from '@/features/asset-detail/api/keys';

describe('Query Key Compatibility', () => {
  /**
   * **Query Key Compatibility**
   *
   * For any asset ID string, assetQueryKeys.detail(id) and
   * assetDetailKeys.detail(id) produce structurally identical arrays
   * with shared root 'assets'.
   */
  it('detail keys from both factories are structurally identical for any asset ID', () => {
    fc.assert(
      fc.property(fc.uuid(), (id: string) => {
        const listFactoryKey = assetQueryKeys.detail(id);
        const detailFactoryKey = assetDetailKeys.detail(id);

        // Both produce arrays of the same length
        expect(listFactoryKey.length).toBe(detailFactoryKey.length);

        // Both are deeply equal
        expect([...listFactoryKey]).toEqual([...detailFactoryKey]);

        // Both share the root 'assets'
        expect(listFactoryKey[0]).toBe('assets');
        expect(detailFactoryKey[0]).toBe('assets');

        // Both contain 'detail' as the second segment
        expect(listFactoryKey[1]).toBe('detail');
        expect(detailFactoryKey[1]).toBe('detail');

        // Both contain the id as the third segment
        expect(listFactoryKey[2]).toBe(id);
        expect(detailFactoryKey[2]).toBe(id);
      }),
      { numRuns: 100 }
    );
  });

  it('both factories share the same root key "assets"', () => {
    fc.assert(
      fc.property(fc.string({ minLength: 1 }), () => {
        // The .all root must be identical
        expect([...assetQueryKeys.all]).toEqual([...assetDetailKeys.all]);
        expect(assetQueryKeys.all[0]).toBe('assets');
      }),
      { numRuns: 100 }
    );
  });

  it('cache invalidation on the shared root propagates to both factories', () => {
    fc.assert(
      fc.property(fc.uuid(), (id: string) => {
        const listDetailKey = assetQueryKeys.detail(id);
        const detailDetailKey = assetDetailKeys.detail(id);

        // A prefix match on the shared root ['assets'] would match both
        const sharedRoot = assetQueryKeys.all;
        const listKeyStartsWithRoot = listDetailKey[0] === sharedRoot[0];
        const detailKeyStartsWithRoot = detailDetailKey[0] === sharedRoot[0];

        expect(listKeyStartsWithRoot).toBe(true);
        expect(detailKeyStartsWithRoot).toBe(true);
      }),
      { numRuns: 100 }
    );
  });
});
