import { describe, expect, it } from 'vitest';
import { isMomentItem, type ContentSearchItem } from '../types';

describe('isMomentItem', () => {
  it('is a segment and nothing else', () => {
    expect(isMomentItem({ documentKind: 'segment', assetId: 'a' } as ContentSearchItem)).toBe(true);
    expect(isMomentItem({ documentKind: 'asset', assetId: 'a' } as ContentSearchItem)).toBe(false);
  });

  it('does not class an entity document as a moment (it has no asset to fetch)', () => {
    // Reached the asset rail on a fresh page load and fetched assets/undefined.
    const entity = { documentKind: 'entity', entityId: 'e-1' } as unknown as ContentSearchItem;
    expect(isMomentItem(entity)).toBe(false);
  });
});
