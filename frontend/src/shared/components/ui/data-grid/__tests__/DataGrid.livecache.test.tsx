/**
 * Full-chain live-cache repro: real QueryClient + useInfiniteQuery →
 * useInfiniteListAdapter → useDataGrid → DataGrid → RacTableBody.
 *
 * Reproduces the browser scenario where a WebSocket-driven `setQueryData`
 * updates the cache under a STABLE query key and the grid must repaint.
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
  status: string;
}

interface Page {
  data: { items: Row[]; pagination: { nextCursor: string | null; hasMore: boolean } };
}

const columns: DataGridColumnDef<Row>[] = [
  { id: 'name', accessorKey: 'name', header: 'Name' },
  { id: 'status', accessorKey: 'status', header: 'Status' },
];

const KEY = ['executions', 'list', {}, 'infinite'] as const;

const page = (items: Row[]): Page => ({
  data: { items, pagination: { nextCursor: null, hasMore: false } },
});

function Grid() {
  const query = useInfiniteQuery<Page, Error, InfiniteData<Page>, typeof KEY, string | undefined>({
    queryKey: KEY,
    // Never actually fetches in the test; we seed + patch the cache directly.
    queryFn: async () => page([{ id: 'a', name: 'Ann', status: 'Running' }]),
    getNextPageParam: () => undefined,
    initialPageParam: undefined,
    notifyOnChangeProps: 'all',
  });
  const server = useInfiniteListAdapter<Row>(query as never);
  const grid = useDataGrid<Row>({
    gridId: 't',
    columns,
    getRowId: (r) => r.id,
    server,
    'aria-label': 'Execs',
  });
  return <DataGrid controller={grid} />;
}

function renderWithClient() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(KEY, {
    pages: [page([{ id: 'a', name: 'Ann', status: 'Running' }])],
    pageParams: [undefined],
  });
  const utils = render(
    <QueryClientProvider client={client}>
      <Grid />
    </QueryClientProvider>
  );
  return { client, ...utils };
}

describe('DataGrid — live cache updates (full chain, stable query key)', () => {
  it('repaints a row cell when setQueryData changes its content (same id)', async () => {
    const { client } = renderWithClient();
    expect(await screen.findByText('Running')).toBeInTheDocument();

    // Mirror a WebSocket status update: same id 'a', new status, brand-new objects.
    client.setQueryData<InfiniteData<Page>>(KEY, (old) => {
      if (!old) return old;
      return {
        ...old,
        pages: old.pages.map((p, i) =>
          i === 0
            ? {
                ...p,
                data: {
                  ...p.data,
                  items: p.data.items.map((it) =>
                    it.id === 'a' ? { ...it, status: 'Succeeded' } : it
                  ),
                },
              }
            : p
        ),
      };
    });

    await waitFor(() => expect(screen.getByText('Succeeded')).toBeInTheDocument());
    expect(screen.queryByText('Running')).toBeNull();
  });

  it('shows a newly-prepended row when setQueryData adds one', async () => {
    const { client } = renderWithClient();
    await screen.findByText('Ann');

    client.setQueryData<InfiniteData<Page>>(KEY, (old) => {
      if (!old) return old;
      const first = old.pages[0];
      return {
        ...old,
        pages: [
          {
            ...first,
            data: {
              ...first.data,
              items: [{ id: 'b', name: 'Bob', status: 'Running' }, ...first.data.items],
            },
          },
          ...old.pages.slice(1),
        ],
      };
    });

    await waitFor(() => expect(screen.getByText('Bob')).toBeInTheDocument());
  });

  // The ACTUAL WebSocket path: invalidateQueries → refetch → queryFn returns the
  // new run. This is what the live hub does; mirrors it faithfully.
  it('repaints on invalidate→refetch that returns a new top row (real WS path)', async () => {
    let current: Row[] = [{ id: 'a', name: 'Ann', status: 'Succeeded' }];
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    function GridRefetch() {
      const query = useInfiniteQuery<
        Page,
        Error,
        InfiniteData<Page>,
        typeof KEY,
        string | undefined
      >({
        queryKey: KEY,
        queryFn: async () => page(current),
        getNextPageParam: () => undefined,
        initialPageParam: undefined,
        notifyOnChangeProps: 'all',
        staleTime: 15_000,
      });
      const server = useInfiniteListAdapter<Row>(query as never);
      const grid = useDataGrid<Row>({
        gridId: 't2',
        columns,
        getRowId: (r) => r.id,
        server,
        'aria-label': 'Execs',
      });
      return <DataGrid controller={grid} />;
    }

    render(
      <QueryClientProvider client={client}>
        <GridRefetch />
      </QueryClientProvider>
    );
    expect(await screen.findByText('Ann')).toBeInTheDocument();

    // New run arrives; a WS event invalidates → refetch pulls it in.
    current = [
      { id: 'b', name: 'Bob', status: 'Running' },
      { id: 'a', name: 'Ann', status: 'Succeeded' },
    ];
    await client.invalidateQueries({ queryKey: ['executions', 'list'] });

    await waitFor(() => expect(screen.getByText('Bob')).toBeInTheDocument());
  });
});
