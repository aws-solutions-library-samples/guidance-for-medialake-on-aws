import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { useDataGrid } from '../use-data-grid';
import { VIEW_STATE_VERSION } from '../state/view-state-persistence';
import type { DataGridColumnDef } from '../types';

interface Row {
  id: string;
  name: string;
}

const data: Row[] = [{ id: 'a', name: 'Ann' }];
const columns: DataGridColumnDef<Row>[] = [
  { id: 'name', accessorKey: 'name', header: 'Name' },
  { id: 'id', accessorKey: 'id', header: 'ID' },
];
const baseOpts = { columns, getRowId: (r: Row) => r.id, data, 'aria-label': 'T' };

afterEach(() => localStorage.clear());

describe('useDataGrid — view-state persistence', () => {
  it('does not persist when persistViewState is off (default)', () => {
    const { result } = renderHook(() =>
      useDataGrid({ ...baseOpts, gridId: 'g1', features: { columnVisibility: true } })
    );
    act(() => result.current.actions.toggleColumnVisibility('id'));
    expect(localStorage.getItem('mlake-grid-view:g1')).toBeNull();
  });

  it('persists column visibility (debounced) and restores it on a fresh controller', async () => {
    const first = renderHook(() =>
      useDataGrid({
        ...baseOpts,
        gridId: 'g2',
        persistViewState: true,
        features: { columnVisibility: true },
      })
    );
    act(() => first.result.current.actions.toggleColumnVisibility('id'));

    await waitFor(() => expect(localStorage.getItem('mlake-grid-view:g2')).not.toBeNull());
    expect(JSON.parse(localStorage.getItem('mlake-grid-view:g2')!).columnVisibility).toEqual({
      id: false,
    });

    const second = renderHook(() =>
      useDataGrid({
        ...baseOpts,
        gridId: 'g2',
        persistViewState: true,
        features: { columnVisibility: true },
      })
    );
    expect(second.result.current.state.columnVisibility).toEqual({ id: false });
  });

  it('never writes density — it is not a per-user preference', async () => {
    // Density has no toggle and is chosen per grid in code, so persisting it would
    // pin a user to a value they cannot change.
    const { result } = renderHook(() =>
      useDataGrid({
        ...baseOpts,
        gridId: 'g2b',
        persistViewState: true,
        features: { columnVisibility: true },
      })
    );
    act(() => result.current.actions.toggleColumnVisibility('id'));

    await waitFor(() => expect(localStorage.getItem('mlake-grid-view:g2b')).not.toBeNull());
    expect(JSON.parse(localStorage.getItem('mlake-grid-view:g2b')!)).not.toHaveProperty('density');
  });

  it('seeds column order from persisted state, dropping unknown ids', () => {
    localStorage.setItem(
      'mlake-grid-view:g3',
      JSON.stringify({
        schemaVersion: VIEW_STATE_VERSION,
        columnOrder: ['ghost', 'id', 'name'],
        columnVisibility: {},
      })
    );
    const { result } = renderHook(() =>
      useDataGrid({
        ...baseOpts,
        gridId: 'g3',
        persistViewState: true,
        features: { reordering: true },
      })
    );
    expect(result.current.state.columnOrder).toEqual(['id', 'name']); // 'ghost' dropped
  });

  it('discards a v1 blob rather than restoring the density it recorded', () => {
    // v1 persisted a density. Honouring that blob would leave anyone who had
    // chosen "comfortable" stuck there, since the toggle no longer exists.
    localStorage.setItem(
      'mlake-grid-view:g3b',
      JSON.stringify({
        schemaVersion: 1,
        columnOrder: ['id', 'name'],
        columnVisibility: { id: false },
        density: 'comfortable',
      })
    );
    const { result } = renderHook(() =>
      useDataGrid({
        ...baseOpts,
        gridId: 'g3b',
        persistViewState: true,
        features: { reordering: true },
      })
    );

    expect(result.current.density).toBe('compact');
    // The whole stale blob is dropped, not just its density.
    expect(result.current.state.columnVisibility).toEqual({});
  });

  it('keeps a stable table instance across unrelated re-renders with persistence on', () => {
    const { result, rerender } = renderHook(
      (p: { data: Row[] }) =>
        useDataGrid({ ...baseOpts, data: p.data, gridId: 'g4', persistViewState: true }),
      { initialProps: { data } }
    );
    const firstTable = result.current.table;
    rerender({ data });
    expect(result.current.table).toBe(firstTable);
  });
});

describe('useDataGrid — persisted visibility vs. a grid that gains a column', () => {
  it('keeps a new column hidden-by-default for a user with persisted state', () => {
    // A returning user's blob predates the new column, and `migrateViewState`
    // drops ids it does not recognise, so it can never contain an entry for one.
    // Persisted visibility therefore has to MERGE over `initialColumnVisibility`
    // rather than replace it — replacing it shipped every newly added column
    // visible to everyone who had ever opened the grid, and hidden to everyone
    // who had not.
    localStorage.setItem(
      'mlake-grid-view:g-gains',
      JSON.stringify({
        schemaVersion: VIEW_STATE_VERSION,
        columnOrder: [],
        columnVisibility: { id: false },
      })
    );

    const withNewColumn: DataGridColumnDef<Row>[] = [
      ...columns,
      { id: 'extra', accessorKey: 'name', header: 'Extra' },
    ];
    const { result } = renderHook(() =>
      useDataGrid({
        ...baseOpts,
        columns: withNewColumn,
        gridId: 'g-gains',
        persistViewState: true,
        features: { columnVisibility: true },
        initialColumnVisibility: { extra: false },
      })
    );

    expect(result.current.state.columnVisibility).toEqual({ extra: false, id: false });
  });

  it('lets a persisted choice override the initial default for the same column', () => {
    // The merge must not undo a user's explicit un-hiding of a hidden-by-default
    // column: their choice is the later write and wins.
    localStorage.setItem(
      'mlake-grid-view:g-override',
      JSON.stringify({
        schemaVersion: VIEW_STATE_VERSION,
        columnOrder: [],
        columnVisibility: { id: true },
      })
    );

    const { result } = renderHook(() =>
      useDataGrid({
        ...baseOpts,
        gridId: 'g-override',
        persistViewState: true,
        features: { columnVisibility: true },
        initialColumnVisibility: { id: false },
      })
    );

    expect(result.current.state.columnVisibility).toEqual({ id: true });
  });
});
