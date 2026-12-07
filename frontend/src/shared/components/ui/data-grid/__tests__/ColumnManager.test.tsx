import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { DataGrid } from '../components/DataGrid';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef } from '../types';

interface Row {
  id: string;
  a: string;
  b: string;
}
const columns: DataGridColumnDef<Row>[] = [
  { id: 'a', accessorKey: 'a', header: 'A' },
  { id: 'b', accessorKey: 'b', header: 'B' },
];

function Harness() {
  const grid = useDataGrid<Row>({
    gridId: 't',
    columns,
    getRowId: (r) => r.id,
    data: [{ id: '1', a: 'a1', b: 'b1' }],
    features: { reordering: true },
    'aria-label': 'T',
  });
  return <DataGrid controller={grid} />;
}

describe('ColumnManager', () => {
  it('opens the column manager listing reorderable columns', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole('button', { name: /columns/i }));
    expect(await screen.findByText('A')).toBeInTheDocument();
    expect(await screen.findByText('B')).toBeInTheDocument();
  });

  it('uses fixed grip and checkbox tracks with one shared label alignment', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole('button', { name: /columns/i }));

    const checkbox = await screen.findByRole('checkbox', { name: /toggle a/i });
    const label = checkbox.closest('label');
    expect(label).toHaveClass('w-full', 'min-w-0');
    expect(label?.parentElement).toHaveClass(
      'grid',
      'grid-cols-[1.25rem_minmax(0,1fr)]',
      'items-center'
    );
    expect(within(label!).getByText('A')).toHaveClass('text-left', 'leading-5');
  });
});

const lockedColumns: DataGridColumnDef<Row>[] = [
  {
    id: 'name',
    accessorKey: 'a',
    header: 'Name',
    enableHiding: false,
  },
  { id: 'middle', accessorKey: 'b', header: 'Middle' },
  {
    id: '__actions',
    header: 'Actions',
    enableHiding: false,
    enableSorting: false,
    cell: () => 'Actions',
  },
];

function LockedHarness() {
  const grid = useDataGrid<Row>({
    gridId: 't-locked',
    columns: lockedColumns,
    getRowId: (r) => r.id,
    data: [{ id: '1', a: 'a1', b: 'b1' }],
    features: { reordering: true },
    initialColumnOrder: ['middle', '__actions', 'name'],
    'aria-label': 'Locked',
  });
  return <DataGrid controller={grid} />;
}

describe('ColumnManager locked columns', () => {
  it('normalizes persisted order, locks Name, and omits built-in Actions', async () => {
    const user = userEvent.setup();
    render(<LockedHarness />);

    expect(screen.getAllByRole('columnheader').map((header) => header.textContent)).toEqual([
      'Name',
      'Middle',
      'Actions',
    ]);

    await user.click(screen.getByRole('button', { name: /columns/i }));
    expect(screen.getByRole('checkbox', { name: /toggle middle/i })).toBeInTheDocument();
    const name = screen.getByRole('checkbox', { name: /toggle name/i });
    expect(name).toBeChecked();
    expect(name).toBeDisabled();
    expect(name.closest('label')?.parentElement).toHaveClass(
      'grid',
      'grid-cols-[1.25rem_minmax(0,1fr)]',
      'items-center'
    );
    expect(screen.queryByRole('checkbox', { name: /toggle actions/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /reorder name/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /reorder actions/i })).toBeNull();
  });
});

function HiddenColumnHarness() {
  const grid = useDataGrid<Row>({
    gridId: 't-visibility',
    columns,
    getRowId: (r) => r.id,
    data: [{ id: '1', a: 'a1', b: 'b1' }],
    features: { reordering: true },
    initialColumnVisibility: { b: false },
    'aria-label': 'T',
  });
  return <DataGrid controller={grid} />;
}

describe('ColumnManager visibility', () => {
  // Regression: the renderers derived the header group straight from the
  // stable `table` ref, so the React Compiler memoized it on first render and
  // the rendered column set never followed a visibility change — toggling a
  // column flipped its checkbox and the controller state while the grid kept
  // showing exactly the same columns (found live: the executions grid's
  // Execution ID column could not be turned on).
  it('renders a hidden column after it is toggled on', async () => {
    const user = userEvent.setup();
    render(<HiddenColumnHarness />);

    // Hidden to start: header B absent, its cell value absent.
    expect(screen.queryByRole('columnheader', { name: 'B' })).not.toBeInTheDocument();
    expect(screen.queryByText('b1')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /columns/i }));
    await user.click(await screen.findByRole('checkbox', { name: /toggle b/i }));
    // The popover renders over the grid, so the table is not in the tree while
    // it is open — assert only after dismissing it, or absence passes for the
    // wrong reason.
    await user.keyboard('{Escape}');

    // The column — and its data — must now be rendered.
    expect(await screen.findByRole('columnheader', { name: 'B' })).toBeInTheDocument();
    expect(await screen.findByText('b1')).toBeInTheDocument();
  });

  it('removes a visible column after it is toggled off', async () => {
    const user = userEvent.setup();
    render(<Harness />);

    expect(await screen.findByRole('columnheader', { name: 'A' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /columns/i }));
    await user.click(await screen.findByRole('checkbox', { name: /toggle a/i }));
    await user.keyboard('{Escape}');

    // B survives, A is gone — proving the grid re-rendered rather than
    // simply being absent from the tree.
    expect(await screen.findByRole('columnheader', { name: 'B' })).toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: 'A' })).not.toBeInTheDocument();
    expect(screen.queryByText('a1')).not.toBeInTheDocument();
  });
});

describe('ColumnManager state reflection', () => {
  // Regression, found live on the executions grid: toggling a column hid and showed it
  // correctly, but every checkbox in the panel stayed ticked forever. `visible` came
  // from `column.getIsVisible()` — reached through the stable `table` ref, so the React
  // Compiler memoized it and it never recomputed. The control worked; it just never
  // admitted which columns were off, which is the one thing the panel is for.
  //
  // The existing tests above dismissed the popover and asserted the GRID, so they
  // passed throughout. This asserts the panel itself.
  //
  // HONEST CAVEAT: these two do NOT fail against the old `column.getIsVisible()` —
  // verified by reverting it. The freeze is React Compiler memoization that jsdom's
  // render path does not reproduce, so this pair documents the contract but cannot
  // guard it. The browser is the only place that catches this class of bug; the reset
  // tests below, being plain state logic, DO fail on the old code.
  it('unticks a column in the panel when it is toggled off', async () => {
    const user = userEvent.setup();
    render(<Harness />);

    await user.click(screen.getByRole('button', { name: /columns/i }));
    const boxA = await screen.findByRole('checkbox', { name: /toggle a/i });
    expect(boxA).toBeChecked();

    await user.click(boxA);
    expect(await screen.findByRole('checkbox', { name: /toggle a/i })).not.toBeChecked();
  });

  it('ticks a hidden column in the panel when it is toggled on', async () => {
    const user = userEvent.setup();
    render(<HiddenColumnHarness />);

    await user.click(screen.getByRole('button', { name: /columns/i }));
    const boxB = await screen.findByRole('checkbox', { name: /toggle b/i });
    expect(boxB).not.toBeChecked();

    await user.click(boxB);
    expect(await screen.findByRole('checkbox', { name: /toggle b/i })).toBeChecked();
  });
});

describe('ColumnManager reset', () => {
  // Regression: `resetColumns` only reset the column ORDER, so the Reset button did
  // nothing at all for the common case — hide some columns, press Reset, nothing
  // happens. It now restores the CONSUMER's declared defaults.
  it('restores hidden-by-default columns to hidden, not to visible', async () => {
    const user = userEvent.setup();
    render(<HiddenColumnHarness />); // `b` ships hidden

    await user.click(screen.getByRole('button', { name: /columns/i }));
    await user.click(await screen.findByRole('checkbox', { name: /toggle b/i }));
    expect(await screen.findByRole('checkbox', { name: /toggle b/i })).toBeChecked();

    await user.click(screen.getByRole('button', { name: /reset/i }));

    // Back to the declared default — hidden — rather than a blank slate that would
    // leave an opt-in column switched on.
    expect(await screen.findByRole('checkbox', { name: /toggle b/i })).not.toBeChecked();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('columnheader', { name: 'B' })).not.toBeInTheDocument();
  });

  it('restores a column the user hid', async () => {
    const user = userEvent.setup();
    render(<Harness />); // both visible by default

    await user.click(screen.getByRole('button', { name: /columns/i }));
    await user.click(await screen.findByRole('checkbox', { name: /toggle a/i }));
    expect(await screen.findByRole('checkbox', { name: /toggle a/i })).not.toBeChecked();

    await user.click(screen.getByRole('button', { name: /reset/i }));
    expect(await screen.findByRole('checkbox', { name: /toggle a/i })).toBeChecked();

    await user.keyboard('{Escape}');
    expect(await screen.findByRole('columnheader', { name: 'A' })).toBeInTheDocument();
  });
});
