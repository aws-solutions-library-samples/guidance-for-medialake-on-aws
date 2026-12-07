import fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import {
  insertRow,
  patchById,
  reconcileId,
  removeById,
  rowStateFromPending,
  type InfiniteList,
} from '../data/reconcile';

interface Item {
  id: string;
  val: number;
}
const getId = (it: Item) => it.id;

const itemArb = fc.record({ id: fc.string(), val: fc.integer() });
const listArb: fc.Arbitrary<InfiniteList<Item>> = fc
  .array(fc.array(itemArb), { minLength: 1, maxLength: 4 })
  .map((pages) => ({
    pages: pages.map((items) => ({
      data: { items, pagination: { nextCursor: null, hasMore: false, pageSize: 20 } },
    })),
    pageParams: pages.map(() => undefined),
  }));

const allItems = (d: InfiniteList<Item>): Item[] => d.pages.flatMap((p) => p.data.items);

describe('reconcile (property-based)', () => {
  it('removeById removes every matching id and is idempotent', () => {
    fc.assert(
      fc.property(listArb, fc.string(), (d, id) => {
        const once = removeById(d, id, getId);
        expect(allItems(once).some((it) => it.id === id)).toBe(false);
        expect(removeById(once, id, getId)).toEqual(once);
      })
    );
  });

  it('insertRow adds exactly one row', () => {
    fc.assert(
      fc.property(listArb, itemArb, (d, item) => {
        expect(allItems(insertRow(d, item)).length).toBe(allItems(d).length + 1);
        expect(allItems(insertRow(d, item, 'end')).length).toBe(allItems(d).length + 1);
      })
    );
  });

  it('insertRow on an empty page set returns the input unchanged', () => {
    const empty: InfiniteList<Item> = { pages: [], pageParams: [] };
    expect(insertRow(empty, { id: 'x', val: 1 })).toEqual(empty);
  });

  it('patchById preserves the row count and applies the patch', () => {
    fc.assert(
      fc.property(listArb, fc.integer(), (d, newVal) => {
        const items = allItems(d);
        if (!items.length) return;
        const targetId = items[0].id;
        const out = allItems(patchById(d, targetId, { val: newVal }, getId));
        expect(out.length).toBe(items.length);
        for (const it of out) if (it.id === targetId) expect(it.val).toBe(newVal);
      })
    );
  });

  it('reconcileId swaps the temp row for the server row, count-preserving', () => {
    fc.assert(
      fc.property(listArb, itemArb, (d, server) => {
        const items = allItems(d);
        if (!items.length) return;
        const tempId = items[0].id;
        const out = allItems(reconcileId(d, tempId, server, getId));
        if (server.id !== tempId) expect(out.some((it) => it.id === tempId)).toBe(false);
        expect(out.length).toBe(items.length);
      })
    );
  });

  it('never mutates the input', () => {
    fc.assert(
      fc.property(listArb, itemArb, (d, item) => {
        const snapshot = JSON.stringify(d);
        insertRow(d, item);
        removeById(d, item.id, getId);
        patchById(d, item.id, { val: 0 }, getId);
        reconcileId(d, item.id, item, getId);
        expect(JSON.stringify(d)).toBe(snapshot);
      })
    );
  });
});

describe('rowStateFromPending', () => {
  it('maps a pending id map into a getRowState fn', () => {
    const getState = rowStateFromPending<Item>(new Map([['a', 'saving']]), getId);
    expect(getState({ id: 'a', val: 1 })).toBe('saving');
    expect(getState({ id: 'b', val: 2 })).toBeUndefined();
  });
});
