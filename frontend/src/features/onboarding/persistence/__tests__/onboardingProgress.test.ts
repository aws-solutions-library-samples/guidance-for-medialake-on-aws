/**
 * deepMerge mirrors the backend `_deep_merge` — the optimistic cache write must
 * produce exactly what the server will store, or the UI flickers back on refetch.
 */

import { describe, expect, it } from 'vitest';
import { deepMerge } from '../onboardingProgress';

describe('deepMerge', () => {
  it('merges keyed maps per key (one tour never clobbers another)', () => {
    const base = { tours: { basics: { status: 'completed', version: 1 } } };
    const out = deepMerge(base, { tours: { assets: { status: 'dismissed', version: 1 } } });
    expect(out.tours).toEqual({
      basics: { status: 'completed', version: 1 },
      assets: { status: 'dismissed', version: 1 },
    });
  });

  it('merges nested manual ticks', () => {
    const base = {
      checklists: { 'tenant-setup': { manual: { branding: true }, collapsed: false } },
    };
    const out = deepMerge(base, { checklists: { 'tenant-setup': { manual: { team: true } } } });
    expect(out.checklists['tenant-setup']).toEqual({
      manual: { branding: true, team: true },
      collapsed: false,
    });
  });

  it('replaces lists and scalars, and a null replaces an object (clearing sample data)', () => {
    const base = { sampleData: { assetIds: ['a'] } as { assetIds: string[] } | null, version: 1 };
    expect(deepMerge(base, { sampleData: null }).sampleData).toBeNull();
    expect(deepMerge({ ids: ['a', 'b'] }, { ids: ['c'] }).ids).toEqual(['c']);
  });

  it('does not mutate its inputs', () => {
    const base = { tours: { basics: { status: 'completed' } } };
    const snapshot = JSON.stringify(base);
    deepMerge(base, { tours: { basics: { status: 'dismissed' } } });
    expect(JSON.stringify(base)).toBe(snapshot);
  });
});
