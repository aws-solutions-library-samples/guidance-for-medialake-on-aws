import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef } from '../types';

interface Row {
  id: string;
  name: string;
  age: number;
}

const data: Row[] = [
  { id: 'a', name: 'Zed', age: 30 },
  { id: 'b', name: 'Ann', age: 25 },
];

const columns: DataGridColumnDef<Row>[] = [
  { id: 'name', accessorKey: 'name', header: 'Name' },
  { id: 'age', accessorKey: 'age', header: 'Age' },
];

const baseOpts = {
  gridId: 'test',
  columns,
  getRowId: (r: Row) => r.id,
  'aria-label': 'Test',
};

describe('useDataGrid', () => {
  it('exposes rows in source order by default and reports not-empty', () => {
    const { result } = renderHook(() => useDataGrid({ ...baseOpts, data }));
    expect(result.current.rows.map((r) => r.original.name)).toEqual(['Zed', 'Ann']);
    expect(result.current.isEmpty).toBe(false);
  });

  it('sorts client-side when sorting is applied', () => {
    const { result } = renderHook(() => useDataGrid({ ...baseOpts, data }));
    act(() => result.current.table.getColumn('name')!.toggleSorting(false));
    expect(result.current.rows.map((r) => r.original.name)).toEqual(['Ann', 'Zed']);
  });

  it('reports empty when data is []', () => {
    const { result } = renderHook(() => useDataGrid({ ...baseOpts, data: [] }));
    expect(result.current.isEmpty).toBe(true);
  });

  it('keeps a stable table instance across unrelated re-renders', () => {
    const { result, rerender } = renderHook(
      (p: { data: Row[] }) => useDataGrid({ ...baseOpts, data: p.data }),
      { initialProps: { data } }
    );
    const firstTable = result.current.table;
    rerender({ data });
    expect(result.current.table).toBe(firstTable);
  });

  it('seeds column filters from initialColumnFilters (e.g. parsed from the URL)', () => {
    const { result } = renderHook(() =>
      useDataGrid({
        ...baseOpts,
        data,
        features: { columnFilters: true },
        initialColumnFilters: [{ id: 'name', value: 'Ann' }],
      })
    );
    expect(result.current.state.columnFilters).toEqual([{ id: 'name', value: 'Ann' }]);
    // The seeded filter is applied to the row model on first render.
    expect(result.current.rows.map((r) => r.original.name)).toEqual(['Ann']);
  });
});
