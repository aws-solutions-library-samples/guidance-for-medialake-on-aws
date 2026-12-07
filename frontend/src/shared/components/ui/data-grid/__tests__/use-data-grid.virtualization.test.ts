import { renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef, ServerAdapter } from '../types';

interface Row {
  id: string;
  name: string;
}

const columns: DataGridColumnDef<Row>[] = [{ id: 'name', accessorKey: 'name', header: 'Name' }];
const small: Row[] = [
  { id: 'a', name: 'Ann' },
  { id: 'b', name: 'Bob' },
];
const many: Row[] = Array.from({ length: 10 }, (_, i) => ({ id: String(i), name: `n${i}` }));

const baseOpts = {
  gridId: 'test-virtual',
  columns,
  getRowId: (r: Row) => r.id,
  'aria-label': 'Test',
};

function makeServer(rows: Row[]): ServerAdapter<Row> {
  return {
    rows,
    isLoading: false,
    isFetchingNextPage: false,
    hasMore: false,
    fetchNextPage: vi.fn(),
    isError: false,
    refetch: vi.fn(),
  };
}

describe('useDataGrid — virtualization flag', () => {
  it('is false by default (no threshold)', () => {
    const { result } = renderHook(() => useDataGrid({ ...baseOpts, data: many }));
    expect(result.current.virtualized).toBe(false);
  });

  it('is false when the row count does not exceed the threshold', () => {
    const { result } = renderHook(() =>
      useDataGrid({ ...baseOpts, data: small, virtualizationThreshold: 5 })
    );
    expect(result.current.virtualized).toBe(false);
  });

  it('is true when the row count exceeds the threshold', () => {
    const { result } = renderHook(() =>
      useDataGrid({ ...baseOpts, data: many, virtualizationThreshold: 5 })
    );
    expect(result.current.virtualized).toBe(true);
  });

  it('counts the fetched server rows against the threshold', () => {
    const { result } = renderHook(() =>
      useDataGrid({ ...baseOpts, server: makeServer(many), virtualizationThreshold: 5 })
    );
    expect(result.current.virtualized).toBe(true);
  });
});
