import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ColumnFiltersState, SortingState } from '@tanstack/react-table';
import { useGridUrlSync } from '../state/use-grid-url-sync';
import { createGridSearchSchema } from '../state/grid-search-schema';
import type { DataGridColumnDef } from '../types';

interface Row {
  name: string;
  status: string;
}

const columns: DataGridColumnDef<Row>[] = [
  { id: 'name', accessorKey: 'name', header: 'Name' },
  { id: 'status', accessorKey: 'status', header: 'Status', meta: { filter: { type: 'select' } } },
];

const adapter = createGridSearchSchema(columns);

function setup(initial: { sorting: SortingState; columnFilters: ColumnFiltersState }) {
  const navigate = vi.fn();
  const view = renderHook(
    (props: { sorting: SortingState; columnFilters: ColumnFiltersState }) =>
      useGridUrlSync({ ...props, adapter, navigate, delayMs: 300 }),
    { initialProps: initial }
  );
  return { navigate, ...view };
}

describe('useGridUrlSync', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('does not navigate on mount (even when seeded from an inbound URL)', () => {
    const { navigate } = setup({ sorting: [{ id: 'name', desc: false }], columnFilters: [] });
    act(() => vi.advanceTimersByTime(400));
    expect(navigate).not.toHaveBeenCalled();
  });

  it('writes the serialized params (debounced) when sort changes', () => {
    const { navigate, rerender } = setup({ sorting: [], columnFilters: [] });
    rerender({ sorting: [{ id: 'name', desc: false }], columnFilters: [] });
    expect(navigate).not.toHaveBeenCalled(); // still within debounce window
    act(() => vi.advanceTimersByTime(300));
    expect(navigate).toHaveBeenCalledWith({ sort: 'name' });
  });

  it('writes filter params and coalesces rapid changes into one navigate', () => {
    const { navigate, rerender } = setup({ sorting: [], columnFilters: [] });
    rerender({ sorting: [], columnFilters: [{ id: 'status', value: 'a' }] });
    act(() => vi.advanceTimersByTime(100));
    rerender({ sorting: [], columnFilters: [{ id: 'status', value: 'ab' }] });
    act(() => vi.advanceTimersByTime(100));
    rerender({ sorting: [], columnFilters: [{ id: 'status', value: 'abc' }] });
    expect(navigate).not.toHaveBeenCalled();
    act(() => vi.advanceTimersByTime(300));
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledWith({ f_status: 'abc' });
  });

  it('clears params when state returns to empty', () => {
    const { navigate, rerender } = setup({
      sorting: [{ id: 'name', desc: true }],
      columnFilters: [],
    });
    rerender({ sorting: [], columnFilters: [] });
    act(() => vi.advanceTimersByTime(300));
    expect(navigate).toHaveBeenCalledWith({});
  });
});
