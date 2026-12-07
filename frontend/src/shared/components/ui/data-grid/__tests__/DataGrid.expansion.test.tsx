import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { DataGrid } from '../components/DataGrid';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef, DataGridFeatures } from '../types';

interface Row {
  id: string;
  name: string;
}

const columns: DataGridColumnDef<Row>[] = [{ id: 'name', accessorKey: 'name', header: 'Name' }];
const data: Row[] = [
  { id: 'a', name: 'Ann' },
  { id: 'b', name: 'Bob' },
];

function Harness({
  features,
  withDetail = true,
  onRowClick,
  getRowCanExpand,
}: {
  features?: DataGridFeatures;
  withDetail?: boolean;
  onRowClick?: (r: Row) => void;
  getRowCanExpand?: (r: Row) => boolean;
}) {
  const grid = useDataGrid<Row>({
    gridId: 't',
    columns,
    getRowId: (r) => r.id,
    data,
    features,
    onRowClick,
    getRowCanExpand,
    renderExpandedRow: withDetail ? (r) => <div>Detail for {r.name}</div> : undefined,
    'aria-label': 'People',
  });
  return <DataGrid controller={grid} />;
}

describe('DataGrid row expansion (RAC path)', () => {
  it('renders no expander column when expansion is off', () => {
    render(<Harness />);
    expect(screen.queryByRole('button', { name: /expand row/i })).toBeNull();
  });

  it('toggles an inline detail row open and closed', async () => {
    const user = userEvent.setup();
    render(<Harness features={{ expansion: true }} />);

    expect(screen.queryByText('Detail for Ann')).toBeNull();

    const expander = screen.getAllByRole('button', { name: /expand row/i })[0];
    expect(expander).toHaveAttribute('aria-expanded', 'false');

    await user.click(expander);
    expect(screen.getByText('Detail for Ann')).toBeInTheDocument();
    // The same control now collapses and reports expanded.
    const collapse = screen.getByRole('button', { name: /collapse row/i });
    expect(collapse).toHaveAttribute('aria-expanded', 'true');

    await user.click(collapse);
    expect(screen.queryByText('Detail for Ann')).toBeNull();
  });

  it('expanding a row does not also trigger the row click handler', async () => {
    const user = userEvent.setup();
    const onRowClick = vi.fn();
    render(<Harness features={{ expansion: true }} onRowClick={onRowClick} />);

    await user.click(screen.getAllByRole('button', { name: /expand row/i })[0]);
    expect(screen.getByText('Detail for Ann')).toBeInTheDocument();
    expect(onRowClick).not.toHaveBeenCalled();
  });

  it('omits the expander on rows that cannot expand', () => {
    render(<Harness features={{ expansion: true }} getRowCanExpand={(r) => r.name === 'Ann'} />);
    // Only one row (Ann) is expandable.
    expect(screen.getAllByRole('button', { name: /expand row/i })).toHaveLength(1);
  });

  it('toggling the expander via keyboard does not activate the row', async () => {
    // The span's onKeyDown stopPropagation is load-bearing for keyboard — guard it.
    const user = userEvent.setup();
    const onRowClick = vi.fn();
    render(<Harness features={{ expansion: true }} onRowClick={onRowClick} />);

    screen.getAllByRole('button', { name: /expand row/i })[0].focus();
    await user.keyboard('{Enter}');
    expect(screen.getByText('Detail for Ann')).toBeInTheDocument();
    expect(onRowClick).not.toHaveBeenCalled();

    await user.keyboard(' '); // Space collapses; still must not activate the row.
    expect(screen.queryByText('Detail for Ann')).toBeNull();
    expect(onRowClick).not.toHaveBeenCalled();
  });
});
