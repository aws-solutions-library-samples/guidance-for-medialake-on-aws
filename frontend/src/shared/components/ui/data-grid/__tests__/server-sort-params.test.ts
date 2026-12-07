/**
 * `serverSortParams` — the shared sort→query-params translation for server mode.
 *
 * Replaced three hand-written per-feature copies (executions, model catalog,
 * templates catalog), each paired with its own `Record<columnId, backendField>`
 * lookup map. The mapping now lives on the column as `meta.sortField`, which is
 * ALSO what makes a column sortable, so the two can no longer drift — the drift is
 * how the executions grid ended up with `end_time` accepted by its API and
 * unreachable from its UI.
 */

import { renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { SortingState } from '@tanstack/react-table';
import { serverSortParams, type SortableColumnLike } from '../utils/sort';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef, ServerAdapter } from '../types';

interface Row {
  id: string;
  status: string;
  startedAt: string;
  endedAt?: string;
}

const columns: SortableColumnLike[] = [
  { id: 'status', meta: { sortField: 'status' } },
  { id: 'startTime', meta: { sortField: 'start_time' } },
  { id: 'endTime', meta: { sortField: 'end_time', sortNulls: 'last' } },
  // No sortField -> the backend cannot sort it.
  { id: 'trigger', meta: {} },
  { id: 'pipeline' },
];

const asc = (id: string): SortingState => [{ id, desc: false }];
const desc = (id: string): SortingState => [{ id, desc: true }];

describe('serverSortParams', () => {
  it('resolves a column id to its backend field and direction', () => {
    expect(serverSortParams(asc('startTime'), columns)).toEqual({
      field: 'start_time',
      order: 'asc',
    });
    expect(serverSortParams(desc('startTime'), columns)).toEqual({
      field: 'start_time',
      order: 'desc',
    });
  });

  it('returns undefined for an empty sort so the CONSUMER picks the fallback', () => {
    // Deliberately not defaulting here: "no explicit sort" means different things per
    // endpoint. Executions send nothing and let the API apply `start_time desc`;
    // the templates catalog must send `sort=name`.
    expect(serverSortParams([], columns)).toBeUndefined();
  });

  it('returns undefined when the sorted column declares no backend field', () => {
    // Reachable if a consumer forces `enableSorting: true` on an unmapped column.
    // Emitting a bogus field would make the backend silently fall back to its default
    // while the header claimed a different order.
    expect(serverSortParams(asc('trigger'), columns)).toBeUndefined();
    expect(serverSortParams(asc('pipeline'), columns)).toBeUndefined();
    expect(serverSortParams(asc('nonexistent'), columns)).toBeUndefined();
  });

  it('carries the column\u2019s null placement through', () => {
    expect(serverSortParams(asc('endTime'), columns)).toEqual({
      field: 'end_time',
      order: 'asc',
      nulls: 'last',
    });
  });

  it('omits `nulls` for a column that does not declare it', () => {
    expect(serverSortParams(asc('status'), columns)).not.toHaveProperty('nulls');
  });

  describe('secondary sort', () => {
    it('attaches the declared secondary, defaulting to descending', () => {
      expect(
        serverSortParams(asc('status'), columns, { secondarySort: { columnId: 'startTime' } })
      ).toEqual({
        field: 'status',
        order: 'asc',
        secondary: { field: 'start_time', order: 'desc' },
      });
    });

    it('honours an explicit ascending secondary', () => {
      const result = serverSortParams(asc('status'), columns, {
        secondarySort: { columnId: 'startTime', desc: false },
      });
      expect(result?.secondary).toEqual({ field: 'start_time', order: 'asc' });
    });

    it('omits the secondary when it IS the primary', () => {
      // Otherwise the same field is sorted twice, which on a cursor endpoint also
      // wastes a component in every cursor.
      const result = serverSortParams(desc('startTime'), columns, {
        secondarySort: { columnId: 'startTime' },
      });
      expect(result).toEqual({ field: 'start_time', order: 'desc' });
      expect(result).not.toHaveProperty('secondary');
    });

    it('drops a secondary whose column has no backend field', () => {
      const result = serverSortParams(asc('status'), columns, {
        secondarySort: { columnId: 'trigger' },
      });
      expect(result).not.toHaveProperty('secondary');
    });
  });

  it('reads only the first sort entry', () => {
    // The grid is single-sort by construction: `cycleColumnSort` calls
    // `toggleSorting` without TanStack's `isMulti` flag, so a header click replaces
    // rather than appends. No list endpoint accepts a sort list either.
    const result = serverSortParams(
      [
        { id: 'status', desc: false },
        { id: 'startTime', desc: true },
      ],
      columns
    );
    expect(result).toEqual({ field: 'status', order: 'asc' });
  });
});

describe('useDataGrid — sortability derives from meta.sortField in server mode', () => {
  const gridColumns: DataGridColumnDef<Row>[] = [
    { id: 'status', accessorKey: 'status', header: 'Status', meta: { sortField: 'status' } },
    {
      id: 'startTime',
      accessorKey: 'startedAt',
      header: 'Started',
      meta: { sortField: 'start_time' },
    },
    { id: 'trigger', accessorKey: 'id', header: 'Trigger' },
  ];

  const server: ServerAdapter<Row> = {
    rows: [{ id: 'a', status: 'succeeded', startedAt: '2026-06-14T10:00:00Z' }],
    isLoading: false,
    isFetchingNextPage: false,
    hasMore: false,
    fetchNextPage: () => {},
    isError: false,
    refetch: () => {},
  };

  const baseOpts = {
    gridId: 'sortability',
    columns: gridColumns,
    getRowId: (r: Row) => r.id,
    'aria-label': 'Sortability',
  };

  it('enables sorting on columns with a sortField and leaves the rest alone', () => {
    const { result } = renderHook(() => useDataGrid<Row>({ ...baseOpts, server }));
    const table = result.current.table;
    expect(table.getColumn('status')?.getCanSort()).toBe(true);
    expect(table.getColumn('startTime')?.getCanSort()).toBe(true);
    // One declaration, so there is no second `enableSorting: false` to forget.
    expect(table.getColumn('trigger')?.getCanSort()).toBe(false);
  });

  it('lets an explicit enableSorting override the derivation', () => {
    const overridden: DataGridColumnDef<Row>[] = [
      // Mapped, but the consumer wants it off (e.g. the axis is degraded).
      {
        id: 'status',
        accessorKey: 'status',
        header: 'S',
        enableSorting: false,
        meta: { sortField: 'status' },
      },
    ];
    const { result } = renderHook(() =>
      useDataGrid<Row>({ ...baseOpts, columns: overridden, server })
    );
    expect(result.current.table.getColumn('status')?.getCanSort()).toBe(false);
  });

  it('does not touch sortability in CLIENT mode', () => {
    // Client mode sorts on the accessor; `meta.sortField` is a server-only concern,
    // so an unmapped column stays sortable as TanStack would have it.
    const { result } = renderHook(() => useDataGrid<Row>({ ...baseOpts, data: [...server.rows] }));
    expect(result.current.table.getColumn('trigger')?.getCanSort()).toBe(true);
  });
});
