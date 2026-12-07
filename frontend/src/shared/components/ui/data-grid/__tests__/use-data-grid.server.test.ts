import { act, renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef, ServerAdapter } from '../types';

interface Row {
  id: string;
  name: string;
  age: number;
}

const serverRows: Row[] = [
  { id: 'a', name: 'Zed', age: 30 },
  { id: 'b', name: 'Ann', age: 25 },
];

const columns: DataGridColumnDef<Row>[] = [
  { id: 'name', accessorKey: 'name', header: 'Name' },
  { id: 'age', accessorKey: 'age', header: 'Age' },
];

const baseOpts = {
  gridId: 'test-server',
  columns,
  getRowId: (r: Row) => r.id,
  'aria-label': 'Server test',
};

function makeServer(overrides: Partial<ServerAdapter<Row>> = {}): ServerAdapter<Row> {
  return {
    rows: serverRows,
    isLoading: false,
    isFetchingNextPage: false,
    hasMore: false,
    fetchNextPage: vi.fn(),
    isError: false,
    refetch: vi.fn(),
    ...overrides,
  };
}

describe('useDataGrid — server mode', () => {
  it('uses server.rows as the row source when no client data is provided', () => {
    const { result } = renderHook(() => useDataGrid({ ...baseOpts, server: makeServer() }));
    expect(result.current.rows.map((r) => r.original.name)).toEqual(['Zed', 'Ann']);
  });

  it('reports empty only when the server has zero rows and is not loading', () => {
    const empty = renderHook(() => useDataGrid({ ...baseOpts, server: makeServer({ rows: [] }) }));
    expect(empty.result.current.isEmpty).toBe(true);

    const loading = renderHook(() =>
      useDataGrid({ ...baseOpts, server: makeServer({ rows: [], isLoading: true }) })
    );
    expect(loading.result.current.isEmpty).toBe(false);

    const populated = renderHook(() => useDataGrid({ ...baseOpts, server: makeServer() }));
    expect(populated.result.current.isEmpty).toBe(false);
  });

  it('exposes a server facade with cursor pagination state', () => {
    const fetchNextPage = vi.fn();
    const { result } = renderHook(() =>
      useDataGrid({
        ...baseOpts,
        server: makeServer({ hasMore: true, isFetchingNextPage: true, fetchNextPage }),
      })
    );
    expect(result.current.server).toBeDefined();
    expect(result.current.server?.hasMore).toBe(true);
    expect(result.current.server?.isFetchingNextPage).toBe(true);
    result.current.server?.fetchNextPage();
    expect(fetchNextPage).toHaveBeenCalledOnce();
  });

  it('client mode leaves the server facade undefined', () => {
    const { result } = renderHook(() => useDataGrid({ ...baseOpts, data: serverRows }));
    expect(result.current.server).toBeUndefined();
  });

  it('notifies onSortingChange and does NOT reorder rows locally (manual sorting)', () => {
    const onSortingChange = vi.fn();
    const { result } = renderHook(() =>
      useDataGrid({ ...baseOpts, server: makeServer(), onSortingChange })
    );

    act(() => result.current.table.getColumn('name')!.toggleSorting(false));

    // The consumer is told to refetch with the new sort…
    expect(onSortingChange).toHaveBeenCalledWith([{ id: 'name', desc: false }]);
    // …but rows stay in server order (no client-side re-sort in server mode).
    expect(result.current.rows.map((r) => r.original.name)).toEqual(['Zed', 'Ann']);
  });

  it('keeps a stable controller table instance across unrelated re-renders in server mode', () => {
    const server = makeServer();
    const { result, rerender } = renderHook(
      (p: { server: ServerAdapter<Row> }) => useDataGrid({ ...baseOpts, server: p.server }),
      { initialProps: { server } }
    );
    const firstTable = result.current.table;
    rerender({ server });
    expect(result.current.table).toBe(firstTable);
  });
});
