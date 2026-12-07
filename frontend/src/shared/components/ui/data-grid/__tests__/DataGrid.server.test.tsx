import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { DataGrid } from '../components/DataGrid';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef, ServerAdapter } from '../types';

interface Row {
  id: string;
  name: string;
}

const columns: DataGridColumnDef<Row>[] = [{ id: 'name', accessorKey: 'name', header: 'Name' }];
const someRows: Row[] = [{ id: 'a', name: 'Ann' }];

function makeServer(overrides: Partial<ServerAdapter<Row>> = {}): ServerAdapter<Row> {
  return {
    rows: someRows,
    isLoading: false,
    isFetchingNextPage: false,
    hasMore: false,
    fetchNextPage: vi.fn(),
    isError: false,
    refetch: vi.fn(),
    ...overrides,
  };
}

function Harness({ server }: { server: ServerAdapter<Row> }) {
  const grid = useDataGrid<Row>({
    gridId: 't',
    columns,
    getRowId: (r) => r.id,
    server,
    'aria-label': 'People',
  });
  return <DataGrid controller={grid} />;
}

describe('DataGrid shell — server mode footer', () => {
  it('shows a Load-more button and fetches the next page on press', async () => {
    const fetchNextPage = vi.fn();
    render(<Harness server={makeServer({ hasMore: true, fetchNextPage })} />);
    const button = screen.getByRole('button', { name: /load more/i });
    await userEvent.click(button);
    expect(fetchNextPage).toHaveBeenCalledOnce();
  });

  it('disables the button and shows a loading label while fetching the next page', () => {
    render(<Harness server={makeServer({ hasMore: true, isFetchingNextPage: true })} />);
    expect(screen.getByRole('button', { name: /loading more/i })).toBeDisabled();
  });

  it('renders NO end-of-list marker when there are rows but no more pages', () => {
    // Reaching the bottom is self-evident: the rows stop. A permanent
    // "End of list" row restated the scrollbar on every table in the app.
    render(<Harness server={makeServer({ hasMore: false })} />);
    expect(screen.queryByText(/end of list/i)).toBeNull();
    expect(screen.queryByRole('button', { name: /load more/i })).toBeNull();
    // Nothing at all is rendered in the footer — not an empty status region.
    expect(document.querySelector('.dg-loadmore')).toBeNull();
  });

  it('offers an inline retry when a subsequent page fails (rows already loaded)', async () => {
    const refetch = vi.fn();
    render(<Harness server={makeServer({ isError: true, refetch })} />);
    await userEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(refetch).toHaveBeenCalledOnce();
  });

  it('renders a retryable error state on initial-load failure (no rows)', async () => {
    const refetch = vi.fn();
    render(<Harness server={makeServer({ rows: [], isError: true, refetch })} />);
    expect(screen.queryByRole('grid')).toBeNull();
    expect(screen.getByRole('alert')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(refetch).toHaveBeenCalledOnce();
  });

  it('renders the empty state when the server returns zero rows', () => {
    render(<Harness server={makeServer({ rows: [] })} />);
    expect(screen.queryByRole('grid')).toBeNull();
    expect(screen.getByRole('status')).toBeInTheDocument();
  });
});
