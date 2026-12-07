import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { DataGrid } from '../components/DataGrid';
import { DataGridToolbar } from '../components/Toolbar';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef, DataGridFeatures, RowAction } from '../types';

interface Row {
  id: string;
  name: string;
}

const columns: DataGridColumnDef<Row>[] = [
  { id: 'name', accessorKey: 'name', header: 'Name' },
  {
    id: '__actions',
    header: 'Actions',
    enableSorting: false,
    meta: { align: 'right' },
  },
];

function Harness({ data, actions }: { data: Row[]; actions?: RowAction<Row>[] }) {
  const grid = useDataGrid<Row>({
    gridId: 't',
    columns,
    getRowId: (r) => r.id,
    data,
    rowActions: actions,
    'aria-label': 'People',
  });
  return <DataGrid controller={grid} />;
}

/** Grid whose header carries consumer-owned chrome. */
function SlotHarness({
  data,
  features,
  external = false,
}: {
  data: Row[];
  features?: DataGridFeatures;
  external?: boolean;
}) {
  const grid = useDataGrid<Row>({
    gridId: 'slot',
    columns,
    getRowId: (r) => r.id,
    data,
    features,
    'aria-label': 'People',
  });
  const filters = <button type="button">My filter</button>;
  if (external) {
    return (
      <>
        <DataGridToolbar controller={grid}>{filters}</DataGridToolbar>
        <DataGrid controller={grid} showToolbar={false} />
      </>
    );
  }
  return <DataGrid controller={grid} toolbar={filters} />;
}

describe('DataGrid shell (RAC path)', () => {
  it('renders rows in a labelled grid', () => {
    render(<Harness data={[{ id: 'a', name: 'Ann' }]} />);
    expect(screen.getByRole('grid', { name: 'People' })).toBeInTheDocument();
    expect(screen.getByText('Ann')).toBeInTheDocument();
  });

  it('renders the empty state (no grid) when there are no rows', () => {
    render(<Harness data={[]} />);
    expect(screen.queryByRole('grid')).toBeNull();
    expect(screen.queryByText('Ann')).toBeNull();
    expect(screen.getByRole('status')).toBeInTheDocument();
  });

  it('renders row actions in the actions column and fires them', async () => {
    const onView = vi.fn();
    render(
      <Harness
        data={[{ id: 'a', name: 'Ann' }]}
        actions={[{ id: 'view', label: 'View', onAction: onView }]}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: 'View' }));
    expect(onView).toHaveBeenCalledWith({ id: 'a', name: 'Ann' });
  });
});

describe('toolbar header', () => {
  it('renders nothing when no feature is on and no slot is passed', () => {
    // The default path must stay unchanged: a grid that opted into no chrome should
    // not gain an empty header row above its column headers.
    const { container } = render(<Harness data={[{ id: 'a', name: 'Ann' }]} />);
    expect(container.querySelector('.dg-toolbar')).toBeNull();
  });

  it('renders consumer chrome in the start region, grid chrome in the end region', () => {
    render(<SlotHarness data={[{ id: 'a', name: 'Ann' }]} features={{ reordering: true }} />);
    const start = document.querySelector('.dg-toolbar-start');
    const end = document.querySelector('.dg-toolbar-end');
    // One row, both kinds of control on it — the point of the slot. Before it, a grid
    // with `reordering` and no `globalFilter` rendered a row containing only the
    // right-aligned column-manager button.
    expect(start).toContainElement(screen.getByRole('button', { name: 'My filter' }));
    expect(end).toContainElement(screen.getByRole('button', { name: /column/i }));
  });

  it('keeps the header when a filter empties the grid', () => {
    // The header holds the controls that PRODUCE the empty state. Tearing it down
    // would stand the user in front of "no results" with no way to widen the filter.
    render(<SlotHarness data={[]} features={{ reordering: true }} />);
    expect(screen.queryByRole('grid')).toBeNull();
    expect(screen.getByRole('status')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'My filter' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /column/i })).toBeInTheDocument();
  });

  it('renders the grid search box alongside the slot rather than replacing it', () => {
    render(<SlotHarness data={[{ id: 'a', name: 'Ann' }]} features={{ globalFilter: true }} />);
    const start = document.querySelector('.dg-toolbar-start');
    expect(start).toContainElement(screen.getByRole('searchbox'));
    expect(start).toContainElement(screen.getByRole('button', { name: 'My filter' }));
  });

  it('can be placed by the consumer instead, without rendering twice', () => {
    // Placing it outside the card keeps the header on the page background; the grid
    // must then not render its own copy.
    render(
      <SlotHarness data={[{ id: 'a', name: 'Ann' }]} features={{ reordering: true }} external />
    );
    expect(document.querySelectorAll('.dg-toolbar')).toHaveLength(1);
    expect(screen.getByRole('button', { name: 'My filter' })).toBeInTheDocument();
    // Still wired to the same controller, so grid chrome works from out there.
    expect(screen.getByRole('button', { name: /column/i })).toBeInTheDocument();
    expect(screen.getByRole('grid', { name: 'People' })).toBeInTheDocument();
  });
});
