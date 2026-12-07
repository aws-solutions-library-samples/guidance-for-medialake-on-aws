import { describe, expect, it } from 'vitest';
import {
  createGridSearchSchema,
  parseSorting,
  serializeSorting,
} from '../state/grid-search-schema';
import type { DataGridColumnDef } from '../types';

interface Row {
  name: string;
  status: string;
  tags: string[];
}

const columns: DataGridColumnDef<Row>[] = [
  { id: 'name', accessorKey: 'name', header: 'Name' },
  { id: 'status', accessorKey: 'status', header: 'Status', meta: { filter: { type: 'select' } } },
  { id: 'tags', accessorKey: 'tags', header: 'Tags', meta: { filter: { type: 'multiselect' } } },
];

describe('serializeSorting / parseSorting', () => {
  it('serializes asc/desc/multi and omits empty', () => {
    expect(serializeSorting([])).toBeUndefined();
    expect(serializeSorting([{ id: 'name', desc: false }])).toBe('name');
    expect(serializeSorting([{ id: 'name', desc: true }])).toBe('-name');
    expect(
      serializeSorting([
        { id: 'name', desc: false },
        { id: 'status', desc: true },
      ])
    ).toBe('name,-status');
  });

  it('parses the inverse', () => {
    expect(parseSorting(undefined)).toEqual([]);
    expect(parseSorting('')).toEqual([]);
    expect(parseSorting('name')).toEqual([{ id: 'name', desc: false }]);
    expect(parseSorting('-name')).toEqual([{ id: 'name', desc: true }]);
    expect(parseSorting('name,-status')).toEqual([
      { id: 'name', desc: false },
      { id: 'status', desc: true },
    ]);
  });
});

describe('createGridSearchSchema', () => {
  const adapter = createGridSearchSchema(columns);

  it('serializes sort + scalar + multiselect filters', () => {
    expect(
      adapter.serialize({
        sorting: [{ id: 'status', desc: true }],
        columnFilters: [
          { id: 'status', value: 'active' },
          { id: 'tags', value: ['a', 'b'] },
        ],
      })
    ).toEqual({ sort: '-status', f_status: 'active', f_tags: 'a,b' });
  });

  it('round-trips: parse ∘ serialize === identity (the asymmetry-bug guard)', () => {
    const state = {
      sorting: [{ id: 'status', desc: true }],
      columnFilters: [
        { id: 'status', value: 'active' },
        { id: 'tags', value: ['a', 'b'] },
      ],
    };
    const back = adapter.parse(adapter.serialize(state));
    expect(back.sorting).toEqual(state.sorting);
    expect(back.columnFilters).toEqual(state.columnFilters);
  });

  it('omits empty values and ignores non-filterable / unknown params', () => {
    expect(
      adapter.serialize({
        sorting: [],
        columnFilters: [
          { id: 'status', value: '' },
          { id: 'tags', value: [] },
          { id: 'name', value: 'x' }, // name is not filterable
        ],
      })
    ).toEqual({});

    const parsed = adapter.parse({ f_status: 'active', f_unknown: 'zzz', other: 'y' });
    expect(parsed.columnFilters).toEqual([{ id: 'status', value: 'active' }]);
    expect(parsed.sorting).toEqual([]);
  });

  it('serializes filters in canonical column order regardless of array order', () => {
    const a = adapter.serialize({
      sorting: [],
      columnFilters: [
        { id: 'tags', value: ['x'] },
        { id: 'status', value: 'active' },
      ],
    });
    const b = adapter.serialize({
      sorting: [],
      columnFilters: [
        { id: 'status', value: 'active' },
        { id: 'tags', value: ['x'] },
      ],
    });
    // Same canonical output → a stable dedup key for useGridUrlSync.
    expect(JSON.stringify(a)).toBe(JSON.stringify(b));
    expect(Object.keys(a)).toEqual(['f_status', 'f_tags']);
  });

  it('schema passes unknown (route-owned) params through instead of stripping them', () => {
    expect(
      adapter.schema.parse({ sort: 'name', f_status: 'a', source: 'search', currentIndex: '3' })
    ).toMatchObject({ sort: 'name', f_status: 'a', source: 'search', currentIndex: '3' });
  });
});
