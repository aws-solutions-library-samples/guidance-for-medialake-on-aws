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

function Harness({ onBulk }: { onBulk: (ids: string[]) => void }) {
  const grid = useDataGrid<Row>({
    gridId: 't',
    columns,
    getRowId: (r) => r.id,
    data: [
      { id: 'a', name: 'Ann' },
      { id: 'b', name: 'Bob' },
    ],
    features: { selection: true },
    bulkActions: [{ id: 'del', label: 'Delete', onAction: onBulk }],
    'aria-label': 'People',
  });
  return <DataGrid controller={grid} />;
}

describe('BulkActionBar', () => {
  it('appears when rows are selected and runs the bulk action with selected ids', async () => {
    const onBulk = vi.fn();
    const user = userEvent.setup();
    render(<Harness onBulk={onBulk} />);
    expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull();
    await user.click(screen.getAllByRole('checkbox')[0]); // select all
    await user.click(screen.getByRole('button', { name: 'Delete' }));
    expect(onBulk).toHaveBeenCalledWith(['a', 'b']);
  });
});
