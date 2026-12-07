import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  RECENT_REMOVAL_TTL_MS,
  cappedFacets,
  forgetRemovals,
  recordRemovals,
  resetRecentRemovals,
  withoutRecentRemovals,
} from '../recentlyRemoved';
import type { Entity } from '../../types';

const e = (id: string) => ({ id, entityTypeId: 'location', name: id }) as Entity;
const facets = {
  total: 10,
  byType: [
    { entityTypeId: 'location', count: 4 },
    { entityTypeId: 'person', count: 6 },
  ],
};

afterEach(() => {
  resetRecentRemovals();
  vi.useRealTimers();
});

describe('recently removed entities', () => {
  it('stay out of list pages while the projection catches up', () => {
    recordRemovals([{ id: 'a', type: 'location' }], facets);
    expect(withoutRecentRemovals([e('a'), e('b')]).map((x) => x.id)).toEqual(['b']);
  });

  it('cap stale counts but never raise them', () => {
    recordRemovals([{ id: 'a', type: 'location' }], facets);
    // A stale server answer still counts the removed entity: capped.
    expect(cappedFacets(facets)).toEqual({
      total: 9,
      byType: [
        { entityTypeId: 'location', count: 3 },
        { entityTypeId: 'person', count: 6 },
      ],
    });
    // A caught-up (or lower) answer is kept: no double subtraction.
    const caughtUp = { total: 9, byType: [{ entityTypeId: 'location', count: 3 }] };
    expect(cappedFacets(caughtUp)).toEqual(caughtUp);
  });

  it('counts several removals of one type', () => {
    recordRemovals(
      [
        { id: 'a', type: 'location' },
        { id: 'b', type: 'location' },
      ],
      facets
    );
    expect(cappedFacets(facets).byType[0].count).toBe(2);
    expect(cappedFacets(facets).total).toBe(8);
  });

  it('a restore forgets the removal', () => {
    recordRemovals([{ id: 'a', type: 'location' }], facets);
    forgetRemovals(['a']);
    expect(withoutRecentRemovals([e('a')])).toHaveLength(1);
    expect(cappedFacets(facets)).toEqual(facets);
  });

  it('expire, after which the server is trusted again', () => {
    vi.useFakeTimers();
    recordRemovals([{ id: 'a', type: 'location' }], facets);
    vi.advanceTimersByTime(RECENT_REMOVAL_TTL_MS + 1);
    expect(withoutRecentRemovals([e('a')])).toHaveLength(1);
    expect(cappedFacets(facets)).toEqual(facets);
  });
});
