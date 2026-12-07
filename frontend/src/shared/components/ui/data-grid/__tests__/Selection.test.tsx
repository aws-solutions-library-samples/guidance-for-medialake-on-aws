import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { DataGrid } from '../components/DataGrid';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef } from '../types';

interface Row {
  id: string;
  name: string;
}
const columns: DataGridColumnDef<Row>[] = [{ id: 'name', accessorKey: 'name', header: 'Name' }];

function Harness({ onRowClick }: { onRowClick?: (r: Row) => void }) {
  const grid = useDataGrid<Row>({
    gridId: 't',
    columns,
    getRowId: (r) => r.id,
    data: [
      { id: 'a', name: 'Ann' },
      { id: 'b', name: 'Bob' },
    ],
    features: { selection: true },
    onRowClick,
    'aria-label': 'People',
  });
  return <DataGrid controller={grid} />;
}

describe('grid selection + row click', () => {
  it('renders a select-all + per-row checkboxes and selecting a row does not fire row click', async () => {
    const onRowClick = vi.fn();
    const user = userEvent.setup();
    render(<Harness onRowClick={onRowClick} />);
    const checkboxes = screen.getAllByRole('checkbox');
    expect(checkboxes.length).toBe(3); // header + 2 rows
    await user.click(checkboxes[1]); // first row checkbox
    expect(onRowClick).not.toHaveBeenCalled(); // stopPropagation
  });

  it('fires onRowClick when a row body cell is clicked', async () => {
    const onRowClick = vi.fn();
    const user = userEvent.setup();
    render(<Harness onRowClick={onRowClick} />);
    await user.click(screen.getByText('Ann'));
    expect(onRowClick).toHaveBeenCalledWith({ id: 'a', name: 'Ann' });
  });
});
