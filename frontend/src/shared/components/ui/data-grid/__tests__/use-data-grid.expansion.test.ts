import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef } from '../types';

interface Row {
  id: string;
  name: string;
}

const data: Row[] = [
  { id: 'a', name: 'Zed' },
  { id: 'b', name: 'Ann' },
];

const columns: DataGridColumnDef<Row>[] = [{ id: 'name', accessorKey: 'name', header: 'Name' }];

const baseOpts = {
  gridId: 'test-expansion',
  columns,
  getRowId: (r: Row) => r.id,
  'aria-label': 'Test',
};

describe('useDataGrid — row expansion', () => {
  it('is off by default: no renderExpandedRow and rows cannot expand', () => {
    const { result } = renderHook(() => useDataGrid({ ...baseOpts, data }));
    expect(result.current.renderExpandedRow).toBeUndefined();
    expect(result.current.rows[0].getCanExpand()).toBe(false);
  });

  it('enables expansion and exposes renderExpandedRow when the feature is on', () => {
    const renderExpandedRow = (r: Row) => `detail-${r.name}`;
    const { result } = renderHook(() =>
      useDataGrid({ ...baseOpts, data, features: { expansion: true }, renderExpandedRow })
    );
    expect(result.current.renderExpandedRow).toBe(renderExpandedRow);
    expect(result.current.rows[0].getCanExpand()).toBe(true);

    act(() => result.current.rows[0].toggleExpanded(true));
    expect(result.current.rows[0].getIsExpanded()).toBe(true);
    expect(result.current.rows[1].getIsExpanded()).toBe(false);
  });

  it('respects a custom getRowCanExpand predicate (TRow, not the TanStack row)', () => {
    const { result } = renderHook(() =>
      useDataGrid({
        ...baseOpts,
        data,
        features: { expansion: true },
        getRowCanExpand: (r) => r.name === 'Zed',
      })
    );
    expect(result.current.rows[0].getCanExpand()).toBe(true); // Zed
    expect(result.current.rows[1].getCanExpand()).toBe(false); // Ann
  });

  it('keeps a stable table instance across unrelated re-renders with expansion on', () => {
    const { result, rerender } = renderHook(
      (p: { data: Row[] }) =>
        useDataGrid({ ...baseOpts, data: p.data, features: { expansion: true } }),
      { initialProps: { data } }
    );
    const firstTable = result.current.table;
    rerender({ data });
    expect(result.current.table).toBe(firstTable);
  });

  it('toggling expanded preserves the table instance but yields a fresh controller bundle', () => {
    const { result } = renderHook(() =>
      useDataGrid({ ...baseOpts, data, features: { expansion: true } })
    );
    const table = result.current.table;
    const bundle = result.current;

    act(() => result.current.rows[0].toggleExpanded(true));

    // The table instance is never recreated…
    expect(result.current.table).toBe(table);
    // …but the controller bundle recomputes so the body re-renders the detail row.
    expect(result.current).not.toBe(bundle);
    expect(result.current.rows[0].getIsExpanded()).toBe(true);
  });
});
