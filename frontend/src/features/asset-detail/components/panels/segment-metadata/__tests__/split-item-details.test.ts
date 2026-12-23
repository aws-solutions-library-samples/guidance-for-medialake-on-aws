import { describe, it, expect } from 'vitest';
import { splitItemDetails } from '../segment-model';
import type { NamespaceFieldDisplay } from '../../../../api/namespace-catalog';

const entries: Array<[string, string]> = [
  ['speakerAssignmentId', 'a-1'],
  ['summary', 'Two sentences.'],
  ['zeta', 'z'],
  ['topic', 'Harbour'],
];

const keys = (rows: Array<[string, string]>) => rows.map(([k]) => k);

const display = (
  order: string[],
  states: Record<string, 'card' | 'more' | 'hidden'> = {},
  unnamedKeys: 'more' | 'hidden' = 'more'
): NamespaceFieldDisplay => ({
  order,
  showOf: (name) => states[name] ?? 'card',
  unnamedKeys,
  jobs: new Map(),
  formats: new Map(),
  labels: new Map(),
});

describe('splitItemDetails', () => {
  it('keeps every entry, in the given order, while the block is unread', () => {
    for (const unread of [undefined, display([], { summary: 'hidden' }, 'hidden')]) {
      const { shown, more } = splitItemDetails(entries, unread);
      expect(keys(shown)).toEqual(keys(entries));
      expect(more).toEqual([]);
    }
  });

  it('orders by the block, puts more fields behind the control and drops hidden ones', () => {
    const { shown, more } = splitItemDetails(
      entries,
      display(['topic', 'summary', 'speakerAssignmentId'], {
        speakerAssignmentId: 'hidden',
        summary: 'more',
      })
    );
    expect(keys(shown)).toEqual(['topic']);
    // `zeta` is a key the block does not name: it follows the more fields.
    expect(keys(more)).toEqual(['summary', 'zeta']);
  });

  it('puts keys the block does not name behind the control, by name', () => {
    const { more } = splitItemDetails(
      [
        ['b', '1'],
        ['a', '2'],
        ['named', '3'],
      ],
      display(['named'])
    );
    expect(keys(more)).toEqual(['a', 'b']);
  });

  it('drops keys the block does not name when it hides them', () => {
    const { shown, more } = splitItemDetails(
      [
        ['b', '1'],
        ['named', '3'],
      ],
      display(['named'], {}, 'hidden')
    );
    expect(keys(shown)).toEqual(['named']);
    expect(more).toEqual([]);
  });
});
