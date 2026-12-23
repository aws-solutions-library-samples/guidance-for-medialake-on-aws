/**
 * Which fields a card shows, and in what order: the pure functions on the one list.
 */
import { describe, it, expect } from 'vitest';
import {
  displayOrder,
  readFieldDisplay,
  readUnnamedKeys,
  showOfFrom,
  splitForDisplay,
  type FieldDisplayEntry,
  type FieldShow,
} from '../metadata-model';

const keys = (rows: Array<[string, unknown]>) => rows.map(([k]) => k);
const list = (...names: string[]): FieldDisplayEntry[] =>
  names.map((name) => ({ name, show: 'card' as const }));
const states = (map: Record<string, FieldShow>) => (name: string) => map[name] ?? 'card';

describe('displayOrder', () => {
  it('puts the listed names first, in list order, and the rest after in version order', () => {
    expect(displayOrder(['a', 'b', 'c', 'd'], list('c', 'a'))).toEqual(['c', 'a', 'b', 'd']);
  });

  it('is the version order when nothing is saved', () => {
    expect(displayOrder(['a', 'b'], [])).toEqual(['a', 'b']);
  });

  it('ignores a listed name the version does not carry', () => {
    expect(displayOrder(['a', 'b'], list('gone', 'b'))).toEqual(['b', 'a']);
  });

  it('never lists a name twice', () => {
    expect(displayOrder(['a', 'b', 'a'], list('b', 'b', 'a'))).toEqual(['b', 'a']);
  });

  it('does not depend on the state of an entry', () => {
    const saved: FieldDisplayEntry[] = [
      { name: 'c', show: 'hidden' },
      { name: 'a', show: 'more' },
    ];
    expect(displayOrder(['a', 'b', 'c'], saved)).toEqual(['c', 'a', 'b']);
  });
});

describe('splitForDisplay', () => {
  it('shows card fields with a value in the given order', () => {
    const { shown, more } = splitForDisplay(
      { a: 1, b: 2, c: 3 },
      ['c', 'a', 'b'],
      states({}),
      'more'
    );
    expect(keys(shown)).toEqual(['c', 'a', 'b']);
    expect(more).toEqual([]);
  });

  it('skips a field with no value, null included', () => {
    const { shown } = splitForDisplay(
      { a: null, b: 0, c: '' },
      ['a', 'b', 'c', 'd'],
      states({}),
      'more'
    );
    expect(keys(shown)).toEqual(['b', 'c']);
  });

  it('puts more fields under more, in the given order', () => {
    const { shown, more } = splitForDisplay(
      { a: 1, b: 2, c: 3 },
      ['a', 'b', 'c'],
      states({ c: 'more', a: 'more' }),
      'more'
    );
    expect(keys(shown)).toEqual(['b']);
    expect(keys(more)).toEqual(['a', 'c']);
  });

  it('drops hidden fields from both lists', () => {
    const { shown, more } = splitForDisplay(
      { a: 1, b: 2, c: 3 },
      ['a', 'b', 'c'],
      states({ a: 'hidden', c: 'more' }),
      'more'
    );
    expect(keys(shown)).toEqual(['b']);
    expect(keys(more)).toEqual(['c']);
  });

  it('puts unnamed keys after the more fields, by name', () => {
    const { shown, more } = splitForDisplay(
      { zeta: 1, a: 2, alpha: 3, b: 4 },
      ['a', 'b'],
      states({ b: 'more' }),
      'more'
    );
    expect(keys(shown)).toEqual(['a']);
    expect(keys(more)).toEqual(['b', 'alpha', 'zeta']);
  });

  it('drops unnamed keys when they are hidden', () => {
    const { shown, more } = splitForDisplay(
      { zeta: 1, a: 2, b: 4 },
      ['a', 'b'],
      states({ b: 'more' }),
      'hidden'
    );
    expect(keys(shown)).toEqual(['a']);
    expect(keys(more)).toEqual(['b']);
  });

  it('shows everything in stored order and hides nothing while there is no order yet', () => {
    const { shown, more } = splitForDisplay(
      { z: 1, a: 2, n: null },
      [],
      states({ z: 'hidden' }),
      'hidden'
    );
    expect(keys(shown)).toEqual(['z', 'a']);
    expect(more).toEqual([]);
  });
});

describe('the readers', () => {
  it('reads a list, defaulting a missing or unknown state to card', () => {
    expect(
      readFieldDisplay([
        { name: 'a', show: 'hidden' },
        { name: 'b' },
        { name: 'c', show: 'x' },
        7,
        {},
      ])
    ).toEqual([
      { name: 'a', show: 'hidden' },
      { name: 'b', show: 'card' },
      { name: 'c', show: 'card' },
    ]);
  });

  it('reads a missing or null list as empty', () => {
    expect(readFieldDisplay(undefined)).toEqual([]);
    expect(readFieldDisplay(null)).toEqual([]);
  });

  it('reads unnamed keys as more unless hidden', () => {
    expect(readUnnamedKeys(undefined)).toBe('more');
    expect(readUnnamedKeys(null)).toBe('more');
    expect(readUnnamedKeys('hidden')).toBe('hidden');
  });

  it('looks a state up by name, card when unlisted, first entry winning', () => {
    const showOf = showOfFrom([
      { name: 'a', show: 'hidden' },
      { name: 'a', show: 'more' },
    ]);
    expect(showOf('a')).toBe('hidden');
    expect(showOf('zzz')).toBe('card');
  });
});
