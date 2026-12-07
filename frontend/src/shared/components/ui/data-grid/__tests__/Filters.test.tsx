import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { DataGrid } from '../components/DataGrid';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef } from '../types';

interface Row {
  id: string;
  name: string;
  status: string;
}
const columns: DataGridColumnDef<Row>[] = [
  { id: 'name', accessorKey: 'name', header: 'Name' },
  {
    id: 'status',
    accessorKey: 'status',
    header: 'Status',
    filterFn: 'arrIncludesSome',
    meta: {
      filter: {
        type: 'multiselect',
        options: [
          { value: 'active', label: 'Active' },
          { value: 'archived', label: 'Archived' },
        ],
      },
    },
  },
];

function Harness() {
  const grid = useDataGrid<Row>({
    gridId: 't',
    columns,
    getRowId: (r) => r.id,
    data: [
      { id: 'a', name: 'Ann', status: 'active' },
      { id: 'b', name: 'Bob', status: 'archived' },
    ],
    features: { columnFilters: true },
    'aria-label': 'People',
  });
  return <DataGrid controller={grid} />;
}

describe('per-column multiselect filter', () => {
  it('filters to selected values', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    expect(screen.getByText('Ann')).toBeInTheDocument();
    expect(screen.getByText('Bob')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /filter status/i }));
    await user.click(screen.getByRole('checkbox', { name: 'Archived' }));
    expect(screen.queryByText('Ann')).toBeNull();
    expect(screen.getByText('Bob')).toBeInTheDocument();
  });
});
