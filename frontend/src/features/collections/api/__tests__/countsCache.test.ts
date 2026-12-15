import { describe, expect, it } from 'vitest';
import { QueryClient } from '@tanstack/react-query';
import { makeCollection } from '../../__tests__/fixtures';
import { applyItemCountDelta, withItemDelta } from '../countsCache';
import { collectionKeys } from '../keys';
import type { Collection } from '../../types';

const row = (id: string, path: string[], itemCount: number, subtreeItemCount: number) =>
  makeCollection({
    id,
    path,
    counts: {
      itemCount,
      subCollectionCount: 0,
      subtreeItemCount,
      subtreeCollectionCount: 0,
      asOf: 'T',
    },
  });

describe('withItemDelta', () => {
  it("moves the collection's own counts, an ancestor's subtree count, and nothing else", () => {
    const own = withItemDelta(row('c', ['p'], 4, 6), 'c', 2);
    expect(own.counts).toMatchObject({ itemCount: 6, subtreeItemCount: 8, asOf: 'T' });

    const ancestor = withItemDelta(row('p', [], 1, 6), 'c', 2, ['p']);
    expect(ancestor.counts).toMatchObject({ itemCount: 1, subtreeItemCount: 8 });
    // A descendant's counts are its own subtree: unchanged.
    const descendant = row('d', ['c'], 1, 1);
    expect(withItemDelta(descendant, 'c', 2, ['p'])).toBe(descendant);

    const other = row('x', ['q'], 1, 1);
    expect(withItemDelta(other, 'c', 2)).toBe(other);
  });

  it('never goes below zero', () => {
    expect(withItemDelta(row('c', [], 1, 1), 'c', -5).counts).toMatchObject({
      itemCount: 0,
      subtreeItemCount: 0,
    });
  });
});

describe('applyItemCountDelta', () => {
  it('patches the detail record and every cached list shape', () => {
    const qc = new QueryClient();
    qc.setQueryData(collectionKeys.detail('c'), row('c', ['p'], 4, 4));
    qc.setQueryData(collectionKeys.list({}), {
      pages: [{ data: { items: [row('c', ['p'], 4, 4), row('z', [], 9, 9), row('p', [], 0, 4)] } }],
    });
    qc.setQueryData(collectionKeys.children('p'), {
      pages: [{ data: { items: [row('c', ['p'], 4, 4)] } }],
    });

    applyItemCountDelta(qc, 'c', 3);

    expect(qc.getQueryData<Collection>(collectionKeys.detail('c'))?.counts.itemCount).toBe(7);
    const list = qc.getQueryData<{ pages: { data: { items: Collection[] } }[] }>(
      collectionKeys.list({})
    );
    expect(list?.pages[0].data.items.map((c) => c.counts.itemCount)).toEqual([7, 9, 0]);
    // The ancestor `p` gained the items in its subtree.
    expect(list?.pages[0].data.items[2].counts.subtreeItemCount).toBe(7);
    const kids = qc.getQueryData<{ pages: { data: { items: Collection[] } }[] }>(
      collectionKeys.children('p')
    );
    expect(kids?.pages[0].data.items[0].counts.subtreeItemCount).toBe(7);
  });

  it('does nothing for a zero delta', () => {
    const qc = new QueryClient();
    const original = row('c', [], 4, 4);
    qc.setQueryData(collectionKeys.detail('c'), original);
    applyItemCountDelta(qc, 'c', 0);
    expect(qc.getQueryData(collectionKeys.detail('c'))).toBe(original);
  });
});
