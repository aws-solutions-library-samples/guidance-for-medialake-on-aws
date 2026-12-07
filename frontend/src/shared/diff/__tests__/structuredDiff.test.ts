/**
 * structuredDiff — the one diff core, tested as a function.
 *
 * Each group pins a decision the UI leans on: how arrays read, what "subtle"
 * means, and — above all — that the two baseline modes tell different, correct
 * stories about the same history.
 */
import { describe, it, expect } from 'vitest';
import {
  compareVersions,
  changedRows,
  flatten,
  formatLeaf,
  isLongText,
  setDelta,
  type DiffVersion,
} from '../structuredDiff';

const v = (id: string, value: unknown): DiffVersion<{ id: string }> => ({
  id,
  value,
  meta: { id },
});

const cell = (m: ReturnType<typeof compareVersions>, path: string, col: number) => {
  const row = m.rows.find((r) => r.path === path);
  if (!row) throw new Error(`no row for ${path}: ${m.rows.map((r) => r.path).join(', ')}`);
  return row.cells[col];
};

describe('flatten', () => {
  it('flattens nested objects to dotted paths', () => {
    const f = flatten({ a: { b: { c: 1 } }, d: 'x' });
    expect([...f.keys()].sort()).toEqual(['a.b.c', 'd']);
    expect(f.get('a.b.c')).toBe(1);
  });

  it('keeps an array of primitives whole so it can be compared as a set', () => {
    const f = flatten({ topics: ['a', 'b'] });
    expect(f.get('topics')).toEqual(['a', 'b']);
  });

  it('walks an array of objects positionally', () => {
    const f = flatten({ items: [{ name: 'x' }, { name: 'y' }] });
    expect([...f.keys()].sort()).toEqual(['items[0].name', 'items[1].name']);
  });

  it('quotes a key containing a dot so the path stays reversible', () => {
    const f = flatten({ 'a.b': 1 });
    expect([...f.keys()]).toEqual(['["a.b"]']);
  });

  it('records an empty object and empty array as leaves rather than losing them', () => {
    const f = flatten({ empty: {}, none: [] });
    expect(f.get('empty')).toEqual({});
    expect(f.get('none')).toEqual([]);
  });

  it('treats a bare scalar as a single root row', () => {
    const f = flatten('hello');
    expect([...f.entries()]).toEqual([['', 'hello']]);
  });
});

describe('compareVersions — two columns', () => {
  it('marks the leftmost column as the baseline, never a change', () => {
    const m = compareVersions([v('1', { a: 1 }), v('2', { a: 2 })]);
    expect(cell(m, 'a', 0).status).toBe('baseline');
    expect(cell(m, 'a', 1).status).toBe('modified');
  });

  it('classifies added, removed, modified and unchanged', () => {
    const m = compareVersions([
      v('1', { keep: 'k', drop: 'd', change: 'x' }),
      v('2', { keep: 'k', add: 'a', change: 'y' }),
    ]);
    expect(cell(m, 'keep', 1).status).toBe('unchanged');
    expect(cell(m, 'drop', 1).status).toBe('removed');
    expect(cell(m, 'add', 1).status).toBe('added');
    expect(cell(m, 'change', 1).status).toBe('modified');
    expect(m.changedCount).toBe(3);
  });

  it('a path absent in both columns is unchanged, not removed', () => {
    const m = compareVersions([v('1', { a: 1 }), v('2', { a: 1 }), v('3', { a: 1, b: 2 })]);
    // `b` exists only in column 3; in column 2 it is absent in both 2 and its baseline.
    expect(cell(m, 'b', 1).status).toBe('unchanged');
    expect(cell(m, 'b', 2).status).toBe('added');
  });

  it('a value that changes only in whitespace or case is modified but subtle', () => {
    const m = compareVersions([v('1', { s: 'A blue  circle' }), v('2', { s: 'a blue circle ' })]);
    const c = cell(m, 's', 1);
    expect(c.status).toBe('modified');
    expect(c.subtle).toBe(true);
    expect(m.rows[0].subtleOnly).toBe(true);
  });

  it('a real edit is not subtle', () => {
    const m = compareVersions([v('1', { s: 'circle' }), v('2', { s: 'square' })]);
    expect(cell(m, 's', 1).subtle).toBeUndefined();
  });
});

describe('compareVersions — arrays', () => {
  it('compares arrays of primitives as sets and reports the delta', () => {
    const m = compareVersions([
      v('1', { topics: ['a', 'b', 'c'] }),
      v('2', { topics: ['a', 'c', 'd'] }),
    ]);
    const c = cell(m, 'topics', 1);
    expect(c.status).toBe('modified');
    expect(c.setDelta).toEqual({ added: ['d'], removed: ['b'] });
  });

  it('a reordered primitive array is unchanged', () => {
    const m = compareVersions([v('1', { topics: ['a', 'b'] }), v('2', { topics: ['b', 'a'] })]);
    expect(cell(m, 'topics', 1).status).toBe('unchanged');
  });

  it('compares arrays of objects positionally', () => {
    const m = compareVersions([
      v('1', { items: [{ n: 'x' }, { n: 'y' }] }),
      v('2', { items: [{ n: 'x' }, { n: 'z' }] }),
    ]);
    expect(cell(m, 'items[0].n', 1).status).toBe('unchanged');
    expect(cell(m, 'items[1].n', 1).status).toBe('modified');
  });

  it('sorts positional paths numerically', () => {
    const many = { items: Array.from({ length: 12 }, (_, i) => ({ n: i })) };
    const m = compareVersions([v('1', many), v('2', many)]);
    const idx = (p: string) => m.rows.findIndex((r) => r.path === p);
    expect(idx('items[2].n')).toBeLessThan(idx('items[10].n'));
  });
});

describe('compareVersions — baseline modes across four columns', () => {
  // v1 → v2 changes `s`; v3 keeps it; v4 reverts it.
  const history = [
    v('1', { s: 'one', t: 'same' }),
    v('2', { s: 'two', t: 'same' }),
    v('3', { s: 'two', t: 'same' }),
    v('4', { s: 'one', t: 'same' }),
  ];

  it('"first" compares every column to the oldest — a revert reads as unchanged', () => {
    const m = compareVersions(history, { baseline: 'first' });
    expect(cell(m, 's', 1).status).toBe('modified');
    expect(cell(m, 's', 2).status).toBe('modified');
    expect(cell(m, 's', 3).status).toBe('unchanged'); // back to the v1 value
  });

  it('"previous" compares each column to its left — the revert is visible', () => {
    const m = compareVersions(history, { baseline: 'previous' });
    expect(cell(m, 's', 1).status).toBe('modified'); // one → two
    expect(cell(m, 's', 2).status).toBe('unchanged'); // two → two
    expect(cell(m, 's', 3).status).toBe('modified'); // two → one
  });

  it('an unchanging field is unchanged in every non-baseline column in both modes', () => {
    for (const baseline of ['first', 'previous'] as const) {
      const m = compareVersions(history, { baseline });
      for (let col = 1; col < 4; col++) expect(cell(m, 't', col).status).toBe('unchanged');
    }
  });

  it('column order is the caller’s — reordering changes what "left" means', () => {
    const reordered = [history[3], history[0]]; // v4 then v1
    const m = compareVersions(reordered, { baseline: 'previous' });
    expect(m.columns.map((c) => c.id)).toEqual(['4', '1']);
    expect(cell(m, 's', 1).status).toBe('unchanged'); // both 'one'
  });

  it('carries column meta through untouched', () => {
    const m = compareVersions(history);
    expect(m.columns[2].meta).toEqual({ id: '3' });
  });
});

describe('changedRows', () => {
  it('filters to rows with a change, and can hide subtle-only rows', () => {
    const m = compareVersions([
      v('1', { a: 'x', b: 'same', c: 'Case' }),
      v('2', { a: 'y', b: 'same', c: 'case' }),
    ]);
    expect(changedRows(m).map((r) => r.path)).toEqual(['a', 'c']);
    expect(changedRows(m, true).map((r) => r.path)).toEqual(['a']);
  });
});

describe('setDelta', () => {
  it('counts duplicates once and ignores order', () => {
    expect(setDelta(['a', 'a', 'b'], ['b', 'c'])).toEqual({ added: ['c'], removed: ['a'] });
  });
});

describe('formatLeaf / isLongText', () => {
  it('formats the display forms a cell needs', () => {
    expect(formatLeaf(undefined, false)).toBe('');
    expect(formatLeaf(null)).toBe('null');
    expect(formatLeaf(['a', 'b'])).toBe('a, b');
    expect(formatLeaf({ k: 1 })).toBe('{\n  "k": 1\n}');
    expect(formatLeaf(42)).toBe('42');
  });

  it('flags long or multi-line strings for the text-diff expansion', () => {
    expect(isLongText('short')).toBe(false);
    expect(isLongText('a\nb')).toBe(true);
    expect(isLongText('x'.repeat(200))).toBe(true);
    expect(isLongText(123)).toBe(false);
  });
});
