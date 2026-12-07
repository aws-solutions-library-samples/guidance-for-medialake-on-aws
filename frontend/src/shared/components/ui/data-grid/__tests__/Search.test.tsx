import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { DataGrid } from '../components/DataGrid';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef } from '../types';

interface Row {
  id: string;
  name: string;
}
const columns: DataGridColumnDef<Row>[] = [{ id: 'name', accessorKey: 'name', header: 'Name' }];

function Harness() {
  const grid = useDataGrid<Row>({
    gridId: 't',
    columns,
    getRowId: (r) => r.id,
    data: [
      { id: 'a', name: 'Ann' },
      { id: 'b', name: 'Bob' },
    ],
    features: { globalFilter: true },
    'aria-label': 'People',
  });
  return <DataGrid controller={grid} />;
}

describe('grid search', () => {
  it('filters rows as the user types in the search box', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    expect(screen.getByText('Ann')).toBeInTheDocument();
    await user.type(screen.getByRole('searchbox'), 'bob');
    expect(screen.queryByText('Ann')).toBeNull();
    expect(screen.getByText('Bob')).toBeInTheDocument();
  });
});
