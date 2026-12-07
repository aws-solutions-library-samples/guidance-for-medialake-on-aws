/**
 * useInfiniteListAdapter — a refetch that returns IDENTICAL data must not
 * re-render every row.
 *
 * React Query's structural sharing (`replaceEqualDeep`) hands back the previous
 * `data` reference when nothing changed and a NEW reference whenever anything
 * did — so `data` identity alone is the right flatten key. The adapter used to
 * also key on `dataUpdatedAt`, which changes on every successful fetch, so each
 * live-update invalidation (an `execution.step` frame, a dashboard poll) that
 * came back unchanged still produced a new rows array, a new TanStack row model,
 * and a full repaint of every visible cell.
 */

import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider, useInfiniteQuery } from '@tanstack/react-query';
import type { InfiniteData } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';
import { DataGrid } from '../components/DataGrid';
import { useDataGrid } from '../use-data-grid';
import { useInfiniteListAdapter } from '../data/server-mode';
import type { DataGridColumnDef } from '../types';

interface Row {
  id: string;
  name: string;
}
interface Page {
  data: { items: Row[]; pagination: { nextCursor: string | null; hasMore: boolean } };
}

const KEY = ['executions', 'list', {}, 'infinite'] as const;
const page = (items: Row[]): Page => ({
  data: { items, pagination: { nextCursor: null, hasMore: false } },
});

describe('useInfiniteListAdapter rows identity', () => {
  it('keeps row identity across a refetch with unchanged data, and repaints when it changes', async () => {
    let current: Row[] = [{ id: 'a', name: 'Ann' }];
    let fetches = 0;
    const rowsSeen: Row[][] = [];

    const columns: DataGridColumnDef<Row>[] = [
      {
        id: 'name',
        accessorKey: 'name',
        header: 'Name',
        cell: ({ row }) => <span>{row.original.name}</span>,
      },
    ];

    function Grid() {
      const query = useInfiniteQuery<
        Page,
        Error,
        InfiniteData<Page>,
        typeof KEY,
        string | undefined
      >({
        queryKey: KEY,
        queryFn: async () => {
          fetches += 1;
          return page(current);
        },
        getNextPageParam: () => undefined,
        initialPageParam: undefined,
        notifyOnChangeProps: 'all',
        staleTime: 15_000,
      });
      const server = useInfiniteListAdapter<Row>(query as never);
      rowsSeen.push(server.rows);
      const grid = useDataGrid<Row>({
        gridId: 'identity',
        columns,
        getRowId: (r) => r.id,
        server,
        'aria-label': 'Execs',
      });
      return <DataGrid controller={grid} />;
    }

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <Grid />
      </QueryClientProvider>
    );
    expect(await screen.findByText('Ann')).toBeInTheDocument();
    expect(fetches).toBe(1);

    // A live-update invalidation whose refetch returns the SAME content.
    const rowsBefore = rowsSeen[rowsSeen.length - 1];
    await client.invalidateQueries({ queryKey: ['executions', 'list'] });
    await waitFor(() => expect(fetches).toBe(2));
    await waitFor(() => expect(client.isFetching()).toBe(0));

    // Measured on this 1-row grid, identical refetch: before the fix the rows
    // array was replaced and the cell rendered twice more; after it the array is
    // reused and the cell renders once more (the grid itself re-renders for the
    // isFetching flip). The saving scales with the number of rows on screen.
    expect(rowsSeen[rowsSeen.length - 1]).toBe(rowsBefore);

    // Content actually changes → rows identity changes and the grid repaints.
    current = [{ id: 'a', name: 'Anne' }];
    await client.invalidateQueries({ queryKey: ['executions', 'list'] });
    await waitFor(() => expect(screen.getByText('Anne')).toBeInTheDocument());
    expect(rowsSeen[rowsSeen.length - 1]).not.toBe(rowsBefore);
  });
});
