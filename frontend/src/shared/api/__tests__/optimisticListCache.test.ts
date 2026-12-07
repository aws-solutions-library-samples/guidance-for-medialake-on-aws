/**
 * Optimistic List Cache Helper Tests
 *
 * Verifies the shape-agnostic list cache helpers used by the resource hook
 * factories to deliver read-your-writes semantics over an eventually-consistent
 * read store. Covers all list cache shapes:
 *   - flat array              (useList / useQuery)
 *   - InfiniteData<...>        (useInfiniteList / useInfiniteQuery)
 *   - single-page ApiListResponse (bespoke hooks caching the raw response)
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { QueryClient, type InfiniteData } from '@tanstack/react-query';
import {
  DEFAULT_RECONCILE_DELAY_MS,
  defaultMatchesFilter,
  extractFiltersFromKey,
  getEntityKey,
  insertEntityIntoLists,
  isInfiniteListData,
  isPlainObject,
  patchEntityInLists,
  removeEntityFromLists,
  restoreLists,
  scheduleListReconcile,
  snapshotLists,
  transformListCache,
} from '@/shared/api/optimisticListCache';
import type { ApiListResponse } from '@/shared/api/types';

interface Entity {
  id: string;
  type?: string;
  name?: string;
  updatedAt?: string;
}

const LISTS_KEY = ['entities', 'list'] as const;
const flatKey = (filters: Record<string, unknown> = {}) => ['entities', 'list', filters] as const;
const infiniteKey = (filters: Record<string, unknown> = {}) =>
  ['entities', 'list', filters, 'infinite'] as const;

function makeInfinite(...pagesItems: Entity[][]): InfiniteData<ApiListResponse<Entity>> {
  return {
    pages: pagesItems.map((items, index) => ({
      data: {
        items,
        pagination: {
          nextCursor: index < pagesItems.length - 1 ? `cursor-${index}` : null,
          hasMore: index < pagesItems.length - 1,
          pageSize: 20,
        },
      },
    })),
    pageParams: pagesItems.map((_, index) => (index === 0 ? undefined : `cursor-${index - 1}`)),
  };
}

const e = (id: string, extra: Partial<Entity> = {}): Entity => ({ id, ...extra });

describe('optimisticListCache — type guards & accessors', () => {
  it('isPlainObject distinguishes objects from arrays/null/primitives', () => {
    expect(isPlainObject({})).toBe(true);
    expect(isPlainObject({ a: 1 })).toBe(true);
    expect(isPlainObject([])).toBe(false);
    expect(isPlainObject(null)).toBe(false);
    expect(isPlainObject('x')).toBe(false);
    expect(isPlainObject(5)).toBe(false);
  });

  it('isInfiniteListData requires both pages and pageParams arrays', () => {
    expect(isInfiniteListData(makeInfinite([e('1')]))).toBe(true);
    expect(isInfiniteListData([e('1')])).toBe(false);
    expect(isInfiniteListData({ pages: [] })).toBe(false); // missing pageParams
    expect(isInfiniteListData({ pages: [], pageParams: [] })).toBe(true);
    expect(isInfiniteListData(undefined)).toBe(false);
  });

  it('getEntityKey reads the configured key field as a string', () => {
    expect(getEntityKey({ id: 'abc' }, 'id')).toBe('abc');
    expect(getEntityKey({ assetId: 42 }, 'assetId')).toBe('42');
    expect(getEntityKey({ id: null }, 'id')).toBeUndefined();
    expect(getEntityKey({}, 'id')).toBeUndefined();
    expect(getEntityKey('nope', 'id')).toBeUndefined();
  });

  it('extractFiltersFromKey returns the embedded filters object', () => {
    expect(extractFiltersFromKey(['entities', 'list', { type: 'person' }])).toEqual({
      type: 'person',
    });
    expect(extractFiltersFromKey(['entities', 'list', { q: 'x' }, 'infinite'])).toEqual({ q: 'x' });
    expect(extractFiltersFromKey(['entities', 'list'])).toEqual({});
  });
});

describe('optimisticListCache — transformListCache', () => {
  it('maps a flat array (pageIndex 0)', () => {
    const result = transformListCache<Entity>([e('1'), e('2')], (items, pageIndex) => {
      expect(pageIndex).toBe(0);
      return items.filter((it) => it.id !== '1');
    });
    expect(result).toEqual([e('2')]);
  });

  it('maps every page of InfiniteData with correct page indices', () => {
    const data = makeInfinite([e('1')], [e('2'), e('3')]);
    const seenIndices: number[] = [];
    const result = transformListCache<Entity>(data, (items, pageIndex) => {
      seenIndices.push(pageIndex);
      return items;
    }) as InfiniteData<ApiListResponse<Entity>>;

    expect(seenIndices).toEqual([0, 1]);
    expect(result.pages[0].data.items).toEqual([e('1')]);
    expect(result.pages[1].data.items).toEqual([e('2'), e('3')]);
    // pagination is preserved
    expect(result.pages[0].data.pagination.hasMore).toBe(true);
  });

  it('returns null/undefined and unknown shapes untouched', () => {
    expect(transformListCache(undefined, (i) => i)).toBeUndefined();
    expect(transformListCache(null, (i) => i)).toBeNull();
    const weird = { foo: 'bar' };
    expect(transformListCache(weird, (i) => i)).toBe(weird);
  });
});

describe('optimisticListCache — defaultMatchesFilter', () => {
  it('matches when entity field equals filter value', () => {
    expect(defaultMatchesFilter(e('1', { type: 'person' }), { type: 'person' })).toBe(true);
  });

  it('excludes when entity field disagrees with filter value', () => {
    expect(defaultMatchesFilter(e('1', { type: 'organization' }), { type: 'person' })).toBe(false);
  });

  it('ignores pagination/sort/search keys', () => {
    expect(
      defaultMatchesFilter(e('1', { type: 'person' }), {
        pageSize: 20,
        sortBy: 'name',
        search: 'foo',
        cursor: 'abc',
      })
    ).toBe(true);
  });

  it('treats array filter as an allow-set', () => {
    expect(defaultMatchesFilter(e('1', { type: 'person' }), { type: ['person', 'team'] })).toBe(
      true
    );
    expect(defaultMatchesFilter(e('1', { type: 'asset' }), { type: ['person', 'team'] })).toBe(
      false
    );
  });

  it('does not block on operator-object filters or unknown fields', () => {
    expect(
      defaultMatchesFilter(e('1', { type: 'person' }), {
        size: { operator: 'gte', value: 10 },
      })
    ).toBe(true);
    // entity has no 'status' field -> cannot determine -> do not block
    expect(defaultMatchesFilter(e('1', { type: 'person' }), { status: 'active' })).toBe(true);
  });
});

describe('optimisticListCache — insertEntityIntoLists', () => {
  let qc: QueryClient;

  beforeEach(() => {
    qc = new QueryClient();
  });

  it('prepends to a flat list and de-dupes by key', () => {
    qc.setQueryData(flatKey(), [e('1'), e('2')]);

    insertEntityIntoLists<Entity>(qc, LISTS_KEY, e('3', { name: 'new' }), { keyField: 'id' });
    expect(qc.getQueryData(flatKey())).toEqual([e('3', { name: 'new' }), e('1'), e('2')]);

    // Re-insert same key -> still appears once, at top with latest data
    insertEntityIntoLists<Entity>(qc, LISTS_KEY, e('3', { name: 'updated' }), { keyField: 'id' });
    expect(qc.getQueryData(flatKey())).toEqual([e('3', { name: 'updated' }), e('1'), e('2')]);
  });

  it('inserts into page 0 of an infinite list and de-dupes across all pages', () => {
    // id '5' already exists on page 1 — insertion must not duplicate it.
    qc.setQueryData(infiniteKey(), makeInfinite([e('1')], [e('5'), e('2')]));

    insertEntityIntoLists<Entity>(qc, LISTS_KEY, e('5', { name: 'moved' }), { keyField: 'id' });

    const data = qc.getQueryData(infiniteKey()) as InfiniteData<ApiListResponse<Entity>>;
    expect(data.pages[0].data.items).toEqual([e('5', { name: 'moved' }), e('1')]);
    // removed from page 1 (de-duped) so reconcile can't double it
    expect(data.pages[1].data.items).toEqual([e('2')]);
  });

  it('skips list views whose filters the entity does not match', () => {
    qc.setQueryData(flatKey({ type: 'person' }), [e('p1', { type: 'person' })]);
    qc.setQueryData(flatKey({ type: 'organization' }), [e('o1', { type: 'organization' })]);

    insertEntityIntoLists<Entity>(qc, LISTS_KEY, e('p2', { type: 'person' }), { keyField: 'id' });

    expect(qc.getQueryData(flatKey({ type: 'person' }))).toEqual([
      e('p2', { type: 'person' }),
      e('p1', { type: 'person' }),
    ]);
    // organization view is untouched
    expect(qc.getQueryData(flatKey({ type: 'organization' }))).toEqual([
      e('o1', { type: 'organization' }),
    ]);
  });

  it('positions the row via a comparator when provided (e.g. by name)', () => {
    qc.setQueryData(flatKey(), [e('a', { name: 'Apple' }), e('c', { name: 'Cherry' })]);

    insertEntityIntoLists<Entity>(qc, LISTS_KEY, e('b', { name: 'Banana' }), {
      keyField: 'id',
      comparator: (x, y) => (x.name ?? '').localeCompare(y.name ?? ''),
    });

    expect((qc.getQueryData(flatKey()) as Entity[]).map((it) => it.id)).toEqual(['a', 'b', 'c']);
  });

  it('does not create cache entries for queries that have no data', () => {
    // No data set for any list query.
    insertEntityIntoLists<Entity>(qc, LISTS_KEY, e('1'), { keyField: 'id' });
    expect(qc.getQueryData(flatKey())).toBeUndefined();
  });

  it('respects a custom matchesFilter override', () => {
    qc.setQueryData(flatKey({ onlyEven: true }), [e('2')]);
    insertEntityIntoLists<Entity, { onlyEven?: boolean }>(qc, LISTS_KEY, e('3'), {
      keyField: 'id',
      matchesFilter: (entity, filters) => !filters.onlyEven || Number(entity.id) % 2 === 0,
    });
    // '3' is odd and onlyEven=true -> skipped
    expect(qc.getQueryData(flatKey({ onlyEven: true }))).toEqual([e('2')]);
  });
});

describe('optimisticListCache — removeEntityFromLists', () => {
  let qc: QueryClient;

  beforeEach(() => {
    qc = new QueryClient();
  });

  it('removes from a flat list', () => {
    qc.setQueryData(flatKey(), [e('1'), e('2'), e('3')]);
    removeEntityFromLists<Entity>(qc, LISTS_KEY, '2', 'id');
    expect(qc.getQueryData(flatKey())).toEqual([e('1'), e('3')]);
  });

  it('removes from every page of an infinite list', () => {
    qc.setQueryData(infiniteKey(), makeInfinite([e('1'), e('2')], [e('3'), e('2')]));
    removeEntityFromLists<Entity>(qc, LISTS_KEY, '2', 'id');
    const data = qc.getQueryData(infiniteKey()) as InfiniteData<ApiListResponse<Entity>>;
    expect(data.pages[0].data.items).toEqual([e('1')]);
    expect(data.pages[1].data.items).toEqual([e('3')]);
  });

  it('removes from both shapes simultaneously when both caches exist', () => {
    qc.setQueryData(flatKey(), [e('1'), e('2')]);
    qc.setQueryData(infiniteKey(), makeInfinite([e('2'), e('9')]));
    removeEntityFromLists<Entity>(qc, LISTS_KEY, '2', 'id');
    expect(qc.getQueryData(flatKey())).toEqual([e('1')]);
    expect(
      (qc.getQueryData(infiniteKey()) as InfiniteData<ApiListResponse<Entity>>).pages[0].data.items
    ).toEqual([e('9')]);
  });
});

describe('optimisticListCache — patchEntityInLists', () => {
  let qc: QueryClient;

  beforeEach(() => {
    qc = new QueryClient();
  });

  it('merges a partial patch into matching rows (flat + infinite)', () => {
    qc.setQueryData(flatKey(), [e('1', { name: 'old' }), e('2')]);
    qc.setQueryData(infiniteKey(), makeInfinite([e('1', { name: 'old' })]));

    patchEntityInLists<Entity>(qc, LISTS_KEY, '1', { name: 'new' }, 'id');

    expect(qc.getQueryData(flatKey())).toEqual([e('1', { name: 'new' }), e('2')]);
    expect(
      (qc.getQueryData(infiniteKey()) as InfiniteData<ApiListResponse<Entity>>).pages[0].data
        .items[0]
    ).toEqual(e('1', { name: 'new' }));
  });

  it('replaces a row via a function patch (authoritative entity swap)', () => {
    qc.setQueryData(flatKey(), [e('1', { name: 'old', type: 'a' }), e('2')]);
    const authoritative = e('1', { name: 'server', type: 'b' });
    patchEntityInLists<Entity>(qc, LISTS_KEY, '1', () => authoritative, 'id');
    expect(qc.getQueryData(flatKey())).toEqual([authoritative, e('2')]);
  });
});

describe('optimisticListCache — snapshot/restore', () => {
  let qc: QueryClient;

  beforeEach(() => {
    qc = new QueryClient();
  });

  it('restores both flat and infinite caches to their snapshot', () => {
    const flat = [e('1'), e('2')];
    const infinite = makeInfinite([e('3')]);
    qc.setQueryData(flatKey(), flat);
    qc.setQueryData(infiniteKey(), infinite);

    const snapshot = snapshotLists(qc, LISTS_KEY);

    // Mutate both caches
    removeEntityFromLists<Entity>(qc, LISTS_KEY, '1', 'id');
    insertEntityIntoLists<Entity>(qc, LISTS_KEY, e('99'), { keyField: 'id' });
    expect(qc.getQueryData(flatKey())).not.toEqual(flat);

    // Restore
    restoreLists(qc, snapshot);
    expect(qc.getQueryData(flatKey())).toEqual(flat);
    expect(qc.getQueryData(infiniteKey())).toEqual(infinite);
  });

  it('restoreLists is a no-op for undefined snapshot', () => {
    qc.setQueryData(flatKey(), [e('1')]);
    expect(() => restoreLists(qc, undefined)).not.toThrow();
    expect(qc.getQueryData(flatKey())).toEqual([e('1')]);
  });
});

describe('optimisticListCache — scheduleListReconcile', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('invalidates lists only after the delay elapses', () => {
    const qc = new QueryClient();
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries').mockResolvedValue(undefined);

    scheduleListReconcile(qc, LISTS_KEY, 2000);
    expect(invalidateSpy).not.toHaveBeenCalled();

    vi.advanceTimersByTime(1999);
    expect(invalidateSpy).not.toHaveBeenCalled();

    vi.advanceTimersByTime(1);
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: LISTS_KEY });
  });

  it('uses the default delay when none is provided', () => {
    const qc = new QueryClient();
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries').mockResolvedValue(undefined);

    scheduleListReconcile(qc, LISTS_KEY);
    vi.advanceTimersByTime(DEFAULT_RECONCILE_DELAY_MS);
    expect(invalidateSpy).toHaveBeenCalledTimes(1);
  });
});

// Single-page ApiListResponse shape (shape 3) — bespoke raw-response caches
// (e.g. users-admin list, notifications)

function makeSinglePage(...items: Entity[]): ApiListResponse<Entity> {
  return {
    data: {
      items,
      pagination: { nextCursor: null, hasMore: false, pageSize: 20 },
    },
    meta: { correlationId: 'c-1', timestamp: '2026-01-01T00:00:00Z' },
  };
}

describe('optimisticListCache — single-page ApiListResponse shape', () => {
  let qc: QueryClient;

  beforeEach(() => {
    qc = new QueryClient();
  });

  it('transformListCache maps items inside data.items and preserves meta/pagination', () => {
    const data = makeSinglePage(e('1'), e('2'));
    const result = transformListCache<Entity>(data, (items, pageIndex) => {
      expect(pageIndex).toBe(0);
      return items.filter((it) => it.id !== '1');
    }) as ApiListResponse<Entity>;

    expect(result.data.items).toEqual([e('2')]);
    expect(result.data.pagination).toEqual(data.data.pagination);
    expect(result.meta).toEqual(data.meta);
  });

  it('does not treat a single entity (no data.items array) as a list', () => {
    const detail = { data: { id: '1', name: 'x' } };
    expect(transformListCache<Entity>(detail, (items) => items)).toBe(detail);
  });

  it('inserts into a single-page response cache (top + de-dupe)', () => {
    qc.setQueryData(flatKey(), makeSinglePage(e('1'), e('2')));
    insertEntityIntoLists<Entity>(qc, LISTS_KEY, e('3', { name: 'new' }), { keyField: 'id' });
    const data = qc.getQueryData(flatKey()) as ApiListResponse<Entity>;
    expect(data.data.items.map((it) => it.id)).toEqual(['3', '1', '2']);
  });

  it('removes from a single-page response cache', () => {
    qc.setQueryData(flatKey(), makeSinglePage(e('1'), e('2'), e('3')));
    removeEntityFromLists<Entity>(qc, LISTS_KEY, '2', 'id');
    const data = qc.getQueryData(flatKey()) as ApiListResponse<Entity>;
    expect(data.data.items.map((it) => it.id)).toEqual(['1', '3']);
  });

  it('patches a row in a single-page response cache', () => {
    qc.setQueryData(flatKey(), makeSinglePage(e('1', { name: 'old' }), e('2')));
    patchEntityInLists<Entity>(qc, LISTS_KEY, '1', { name: 'new' }, 'id');
    const data = qc.getQueryData(flatKey()) as ApiListResponse<Entity>;
    expect(data.data.items[0]).toEqual(e('1', { name: 'new' }));
  });

  it('snapshot/restore round-trips a single-page response cache', () => {
    const original = makeSinglePage(e('1'), e('2'));
    qc.setQueryData(flatKey(), original);
    const snapshot = snapshotLists(qc, LISTS_KEY);
    removeEntityFromLists<Entity>(qc, LISTS_KEY, '1', 'id');
    expect((qc.getQueryData(flatKey()) as ApiListResponse<Entity>).data.items).toEqual([e('2')]);
    restoreLists(qc, snapshot);
    expect(qc.getQueryData(flatKey())).toEqual(original);
  });

  it('removes via a composite predicate using transformListCache directly', () => {
    // Mirrors the favorites remove (itemType + itemId composite key).
    interface Fav {
      favoriteId: string;
      itemType: string;
      itemId: string;
    }
    const favKey = ['me-favorites', 'list', {}] as const;
    qc.setQueryData(favKey, {
      data: {
        items: [
          { favoriteId: 'f1', itemType: 'asset', itemId: 'a1' },
          { favoriteId: 'f2', itemType: 'collection', itemId: 'c1' },
        ],
        pagination: { nextCursor: null, hasMore: false, pageSize: 20 },
      },
    });
    qc.setQueriesData({ queryKey: ['me-favorites', 'list'] }, (old: unknown) =>
      transformListCache<Fav>(old, (items) =>
        items.filter((f) => !(f.itemType === 'asset' && f.itemId === 'a1'))
      )
    );
    const data = qc.getQueryData(favKey) as { data: { items: Fav[] } };
    expect(data.data.items.map((f) => f.favoriteId)).toEqual(['f2']);
  });
});
