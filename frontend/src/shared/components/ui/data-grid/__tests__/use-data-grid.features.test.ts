import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef } from '../types';

interface Row {
  id: string;
  name: string;
}
const data: Row[] = [
  { id: 'a', name: 'Ann' },
  { id: 'b', name: 'Bob' },
  { id: 'c', name: 'Cy' },
];
const columns: DataGridColumnDef<Row>[] = [{ id: 'name', accessorKey: 'name', header: 'Name' }];
const base = { gridId: 't', columns, getRowId: (r: Row) => r.id, 'aria-label': 'T' };

describe('useDataGrid features', () => {
  it('selection toggleAll selects all visible rows and clear empties it', () => {
    const { result } = renderHook(() =>
      useDataGrid({ ...base, data, features: { selection: true } })
    );
    expect(result.current.selection.count).toBe(0);
    act(() => result.current.selection.toggleAll());
    expect(result.current.selection.count).toBe(3);
    expect(result.current.selection.isAllSelected).toBe(true);
    act(() => result.current.selection.clear());
    expect(result.current.selection.count).toBe(0);
  });
  it('global filter narrows the rows (client mode)', () => {
    const { result } = renderHook(() =>
      useDataGrid({ ...base, data, features: { globalFilter: true } })
    );
    act(() => result.current.actions.setGlobalFilter('bo'));
    expect(result.current.rows.map((r) => r.original.name)).toEqual(['Bob']);
  });
  it('clears selection when the global filter changes', () => {
    const { result } = renderHook(() =>
      useDataGrid({ ...base, data, features: { selection: true, globalFilter: true } })
    );
    act(() => result.current.selection.toggleAll());
    expect(result.current.selection.count).toBe(3);
    act(() => result.current.actions.setGlobalFilter('a'));
    expect(result.current.selection.count).toBe(0);
  });
});
