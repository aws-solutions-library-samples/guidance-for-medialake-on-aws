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

const columns: DataGridColumnDef<Row>[] = [
  { id: 'name', accessorKey: 'name', header: 'Name' },
  { id: 'note', accessorKey: 'note', header: 'Note' },
];

function Harness({ data }: { data: Row[] }) {
  const grid = useDataGrid<Row>({
    gridId: 't',
    columns,
    getRowId: (r) => r.id,
    data,
    'aria-label': 'People',
  });
  return <DataGrid controller={grid} />;
}

const firstColumnOrder = () =>
  screen.getAllByRole('rowheader').map((c) => (c.textContent || '').trim());

describe('DataGrid sorting via header click', () => {
  it('reorders rows when a sortable column header is clicked', async () => {
    const user = userEvent.setup();
    render(
      <Harness
        data={
          [
            { id: 'a', name: 'Zed' },
            { id: 'b', name: 'Ann' },
          ] as Row[]
        }
      />
    );

    expect(firstColumnOrder()).toEqual(['Zed', 'Ann']);

    const header = screen.getByRole('columnheader', { name: 'Name' });
    // Sortable-but-unsorted column shows the inactive (up/down) affordance.
    expect(header.querySelector('.dg-sort-inactive')).not.toBeNull();

    await user.click(header);

    // Ascending sort should put Ann before Zed.
    expect(firstColumnOrder()).toEqual(['Ann', 'Zed']);
    expect(header).toHaveAttribute('aria-sort', 'ascending');
    // Active sort indicator now shown on the sorted column.
    expect(header.querySelector('.dg-sort-active')).not.toBeNull();
  });

  it('cycles ascending -> descending -> unsorted (restores original order)', async () => {
    const user = userEvent.setup();
    // Original order is distinct from both ascending and descending.
    render(
      <Harness
        data={
          [
            { id: 'a', name: 'Mid' },
            { id: 'b', name: 'Zed' },
            { id: 'c', name: 'Ann' },
          ] as Row[]
        }
      />
    );
    const header = screen.getByRole('columnheader', { name: 'Name' });
    expect(firstColumnOrder()).toEqual(['Mid', 'Zed', 'Ann']); // original

    await user.click(header); // -> ascending
    expect(header).toHaveAttribute('aria-sort', 'ascending');
    expect(firstColumnOrder()).toEqual(['Ann', 'Mid', 'Zed']);

    await user.click(header); // -> descending
    expect(header).toHaveAttribute('aria-sort', 'descending');
    expect(firstColumnOrder()).toEqual(['Zed', 'Mid', 'Ann']);

    await user.click(header); // -> unsorted, back to original
    expect(header).toHaveAttribute('aria-sort', 'none');
    expect(firstColumnOrder()).toEqual(['Mid', 'Zed', 'Ann']);
    expect(header.querySelector('.dg-sort-active')).toBeNull();
    expect(header.querySelector('.dg-sort-inactive')).not.toBeNull();
  });
});

describe('DataGrid sorting — externally provided sort state', () => {
  /**
   * The RAC `sortDescriptor` must come from the controller's `state.sorting`, not
   * from a `table.getState()` read. `table` is a stable ref, so a value derived
   * only from it is memoized on first render by the React Compiler and never
   * updates — which silently left `aria-sort="none"` on every header in the
   * production build while the grid was visibly sorted. Seeding the sort through
   * `initialSorting` (no click involved) pins the descriptor to controller state.
   */
  function SeededHarness({ data }: { data: Row[] }) {
    const grid = useDataGrid<Row>({
      gridId: 't-seeded',
      columns,
      getRowId: (r) => r.id,
      data,
      initialSorting: [{ id: 'name', desc: true }],
      'aria-label': 'People',
    });
    return <DataGrid controller={grid} />;
  }

  it('announces a seeded sort on the sorted column', () => {
    render(
      <SeededHarness
        data={
          [
            { id: 'a', name: 'Ann' },
            { id: 'b', name: 'Zed' },
          ] as Row[]
        }
      />
    );

    const sorted = screen.getByRole('columnheader', { name: 'Name' });
    const other = screen.getByRole('columnheader', { name: 'Note' });
    expect(sorted).toHaveAttribute('aria-sort', 'descending');
    expect(other).toHaveAttribute('aria-sort', 'none');
    // …and the rows really are in that order (state drives both).
    expect(firstColumnOrder()).toEqual(['Zed', 'Ann']);
  });
});
