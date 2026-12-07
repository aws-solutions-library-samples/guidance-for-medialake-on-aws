/**
 * Live refetch with TRACKED result props (no `notifyOnChangeProps: 'all'`).
 *
 * Measured on the executions hub (compiled build, 6 rows): each live
 * invalidate → refetch re-rendered the whole grid ~4 times (fetch start, data,
 * fetch end, settle) — ~440 cell renders for 3 sort clicks — because the owner
 * opted into every result prop. The adapter only READS `data` (plus
 * isLoading / isFetchingNextPage / hasNextPage / isError / error), and React
 * Query's structural sharing gives `data` a new identity exactly when content
 * changed, so tracked props repaint on real change and skip the rest.
 */
import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider, useInfiniteQuery } from '@tanstack/react-query';
import type { InfiniteData } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';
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

function harness() {
  let current: Row[] = [{ id: 'a', name: 'Ann', status: 'Running' }];
  const renders = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  function Grid() {
    renders();
    const query = useInfiniteQuery<Page, Error, InfiniteData<Page>, typeof KEY, string | undefined>(
      {
        queryKey: KEY,
        queryFn: async () => page(current),
        getNextPageParam: () => undefined,
        initialPageParam: undefined,
        staleTime: 15_000,
      }
    );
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
  render(
    <QueryClientProvider client={client}>
      <Grid />
    </QueryClientProvider>
  );
  return { client, renders, set: (rows: Row[]) => (current = rows) };
}

describe('DataGrid — live refetch with tracked result props', () => {
  it('repaints when a refetch returns changed content', async () => {
    const { client, set } = harness();
    expect(await screen.findByText('Running')).toBeInTheDocument();
    set([{ id: 'a', name: 'Ann', status: 'Succeeded' }]);
    await client.invalidateQueries({ queryKey: ['executions', 'list'] });
    await waitFor(() => expect(screen.getByText('Succeeded')).toBeInTheDocument());
  });

  it('shows a new top row after an invalidate → refetch', async () => {
    const { client, set } = harness();
    await screen.findByText('Ann');
    set([
      { id: 'b', name: 'Bob', status: 'Running' },
      { id: 'a', name: 'Ann', status: 'Running' },
    ]);
    await client.invalidateQueries({ queryKey: ['executions', 'list'] });
    await waitFor(() => expect(screen.getByText('Bob')).toBeInTheDocument());
  });

  it('does not re-render the grid owner for a refetch that returns identical content', async () => {
    const { client, renders } = harness();
    await screen.findByText('Ann');
    await waitFor(() => expect(client.getQueryState(KEY)?.fetchStatus).toBe('idle'));
    const before = renders.mock.calls.length;
    await client.invalidateQueries({ queryKey: ['executions', 'list'] });
    await waitFor(() => expect(client.getQueryState(KEY)?.fetchStatus).toBe('idle'));
    expect(renders.mock.calls.length).toBe(before);
  });
});
