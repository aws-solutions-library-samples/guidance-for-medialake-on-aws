import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  RECENT_REMOVAL_TTL_MS,
  capLinkCount,
  capSummaryLinkCounts,
  cappedFacets,
  forgetLinkCeilings,
  forgetRemovals,
  recordLinkRemoval,
  recordRemovals,
  resetRecentRemovals,
  withoutRecentRemovals,
} from '../recentlyRemoved';
import type { Entity } from '../../types';
import type { ContextSummary } from '../index';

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

describe('link counts', () => {
  it('cap the summary number at what an unlink left, and never raise it', () => {
    recordLinkRemoval('e', 'appearsIn', 'outgoing', 5);
    expect(capLinkCount('e', 'appearsIn', 'outgoing', 5)).toBe(4);
    // A summary that has caught up is under the ceiling: nothing is taken off twice.
    expect(capLinkCount('e', 'appearsIn', 'outgoing', 4)).toBe(4);
    expect(capLinkCount('e', 'appearsIn', 'outgoing', 3)).toBe(3);
  });

  it('lower again on a second removal, and leave other keys alone', () => {
    recordLinkRemoval('e', 'appearsIn', 'outgoing', 5);
    recordLinkRemoval('e', 'appearsIn', 'outgoing', capLinkCount('e', 'appearsIn', 'outgoing', 5));
    expect(capLinkCount('e', 'appearsIn', 'outgoing', 5)).toBe(3);
    expect(capLinkCount('e', 'knows', 'outgoing', 2)).toBe(2);
    expect(capLinkCount('other', 'appearsIn', 'outgoing', 5)).toBe(5);
    expect(capLinkCount('e', 'appearsIn', 'incoming', 5)).toBe(5);
  });

  it('stop capping when the entry expires', () => {
    vi.useFakeTimers();
    recordLinkRemoval('e', 'appearsIn', 'outgoing', 5);
    vi.advanceTimersByTime(RECENT_REMOVAL_TTL_MS + 1);
    expect(capLinkCount('e', 'appearsIn', 'outgoing', 5)).toBe(5);
  });

  it('cap a whole summary, and hand back the same object when nothing is capped', () => {
    const summary = {
      entityId: 'e',
      counts: {
        relationships: [
          { relationshipType: 'appearsIn', direction: 'outgoing', count: 5 },
          { relationshipType: 'knows', direction: 'outgoing', count: 2 },
        ],
        assets: { total: 0, byType: [] },
      },
    } as unknown as ContextSummary;
    expect(capSummaryLinkCounts(summary)).toBe(summary);
    recordLinkRemoval('e', 'appearsIn', 'outgoing', 5);
    expect(capSummaryLinkCounts(summary).counts.relationships.map((r) => r.count)).toEqual([4, 2]);
  });

  it('are lifted by a new link of the type', () => {
    recordLinkRemoval('e', 'appearsIn', 'outgoing', 5);
    forgetLinkCeilings('e', 'appearsIn');
    expect(capLinkCount('e', 'appearsIn', 'outgoing', 6)).toBe(6);
  });
});
