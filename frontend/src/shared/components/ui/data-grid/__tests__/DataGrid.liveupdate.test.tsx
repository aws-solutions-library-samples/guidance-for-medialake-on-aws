import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { DataGrid } from '../components/DataGrid';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef, ServerAdapter } from '../types';

interface Row {
  id: string;
  name: string;
  status: string;
}

const columns: DataGridColumnDef<Row>[] = [
  { id: 'name', accessorKey: 'name', header: 'Name' },
  { id: 'status', accessorKey: 'status', header: 'Status' },
];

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

describe('DataGrid — live in-place row updates (server mode)', () => {
  // Reproduces the realtime bug: a WebSocket-driven refetch swaps row content
  // under STABLE row ids (getRowId). RAC caches its collection by key, so
  // without a content-aware dependency the rendered cells stay stale.
  it('re-renders cell content when a row with the same id gets new field values', () => {
    const { rerender } = render(
      <Harness server={makeServer([{ id: 'a', name: 'Ann', status: 'Running' }])} />
    );
    expect(screen.getByText('Running')).toBeInTheDocument();

    // Same id 'a', new status — mirrors a live status update over the socket.
    rerender(<Harness server={makeServer([{ id: 'a', name: 'Ann', status: 'Succeeded' }])} />);

    expect(screen.getByText('Succeeded')).toBeInTheDocument();
    expect(screen.queryByText('Running')).toBeNull();
  });

  it('re-renders when a new row is prepended (new run at top)', () => {
    const { rerender } = render(
      <Harness server={makeServer([{ id: 'a', name: 'Ann', status: 'Succeeded' }])} />
    );
    rerender(
      <Harness
        server={makeServer([
          { id: 'b', name: 'Bob', status: 'Running' },
          { id: 'a', name: 'Ann', status: 'Succeeded' },
        ])}
      />
    );
    expect(screen.getByText('Bob')).toBeInTheDocument();
    expect(screen.getByText('Running')).toBeInTheDocument();
  });
});
