import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { DataGrid } from '../components/DataGrid';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef } from '../types';

// jsdom has no layout, so the real virtualizer would render 0 rows. Mock it to a
// CONTROLLABLE window (vh.start..vh.start+size) and test VirtualBody's RENDERING
// contract — the windowing math itself is react-virtual's job, not ours.
const vh = vi.hoisted(() => ({ start: 0, size: 12, scrollToIndex: vi.fn() }));
vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: () => ({
    getTotalSize: () => 2000,
    getVirtualItems: () =>
      Array.from({ length: vh.size }, (_, i) => {
        const index = vh.start + i;
        return { index, start: index * 44, size: 44, key: index };
      }),
    scrollToIndex: vh.scrollToIndex,
    measureElement: () => {},
  }),
}));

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
    cell: () => 'Actions',
  },
];
const rows: Row[] = Array.from({ length: 20 }, (_, i) => ({ id: String(i), name: `Item ${i}` }));

function Harness({ onRowClick }: { onRowClick?: (r: Row) => void }) {
  const grid = useDataGrid<Row>({
    gridId: 't',
    columns,
    getRowId: (r) => r.id,
    data: rows,
    virtualizationThreshold: 5,
    onRowClick,
    'aria-label': 'Items',
  });
  return <DataGrid controller={grid} />;
}

describe('VirtualBody (virtualized grid)', () => {
  beforeEach(() => {
    vh.start = 0;
    vh.scrollToIndex.mockClear();
  });

  it('renders a role=grid with the FULL row count and the windowed subset of rows', async () => {
    render(<Harness />);
    const gridEl = await screen.findByRole('grid', { name: 'Items' });
    // aria-rowcount reflects the whole dataset (+ header), not just rendered rows.
    expect(gridEl).toHaveAttribute('aria-rowcount', '21');
    expect(screen.getByRole('columnheader', { name: /name/i })).toBeInTheDocument();
    // Windowed: rows 0–11 render; row 19 is outside the window.
    expect(screen.getByText('Item 0')).toBeInTheDocument();
    expect(screen.getByText('Item 11')).toBeInTheDocument();
    expect(screen.queryByText('Item 19')).toBeNull();
  });

  it('gives each rendered row its absolute aria-rowindex', async () => {
    render(<Harness />);
    await screen.findByRole('grid');
    // Header is row 1; data rows are 2..N.
    const rowEls = screen.getAllByRole('row');
    expect(rowEls[0]).toHaveAttribute('aria-rowindex', '1'); // header
    expect(rowEls[1]).toHaveAttribute('aria-rowindex', '2'); // first data row
  });

  it('sorts client-side when a header is clicked (3-state)', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const header = (await screen.findByRole('columnheader', { name: /name/i })) as HTMLElement;
    expect(header).toHaveAttribute('aria-sort', 'none');
    await user.click(header);
    expect(header).toHaveAttribute('aria-sort', 'ascending');
  });

  it('fires onRowClick when a row is clicked', async () => {
    const user = userEvent.setup();
    const onRowClick = vi.fn();
    render(<Harness onRowClick={onRowClick} />);
    await screen.findByRole('grid');
    await user.click(screen.getByText('Item 0'));
    expect(onRowClick).toHaveBeenCalledWith({ id: '0', name: 'Item 0' });
  });

  it('uses aria-activedescendant pointing at a rendered row once focused', async () => {
    render(<Harness />);
    const gridEl = await screen.findByRole('grid');
    act(() => gridEl.focus());
    const active = gridEl.getAttribute('aria-activedescendant');
    expect(active).toBeTruthy();
    expect(document.getElementById(active!)).not.toBeNull();
  });

  it('marks no row active until the grid is focused', async () => {
    // The active row is a keyboard cursor, and it shares `:hover`'s background —
    // painted on mount it looks exactly like an automatic selection of row 0.
    render(<Harness />);
    const gridEl = await screen.findByRole('grid');
    expect(document.querySelector('[data-active="true"]')).toBeNull();
    expect(gridEl).not.toHaveAttribute('aria-activedescendant');

    act(() => gridEl.focus());
    expect(document.querySelector('[data-active="true"]')).not.toBeNull();
  });

  it('clears the active row when focus leaves the grid', async () => {
    const user = userEvent.setup();
    render(
      <>
        <Harness />
        <button type="button">outside</button>
      </>
    );
    const gridEl = await screen.findByRole('grid');
    act(() => gridEl.focus());
    expect(document.querySelector('[data-active="true"]')).not.toBeNull();

    await user.click(screen.getByRole('button', { name: 'outside' }));
    expect(document.querySelector('[data-active="true"]')).toBeNull();
    expect(gridEl).not.toHaveAttribute('aria-activedescendant');
  });

  it('keeps the active row while focus moves between elements inside the grid', async () => {
    // focusout bubbles, so a naive handler would clear on every internal hop.
    render(<Harness />);
    const gridEl = await screen.findByRole('grid');
    act(() => gridEl.focus());
    const inner = gridEl.querySelector('input, button') as HTMLElement | null;
    if (inner) {
      act(() => inner.focus());
      expect(document.querySelector('[data-active="true"]')).not.toBeNull();
    }
  });

  it('moves virtual focus with ArrowDown and scrolls it into view', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const gridEl = await screen.findByRole('grid');
    act(() => gridEl.focus());
    const first = gridEl.getAttribute('aria-activedescendant');
    expect(first).toBeTruthy();
    await user.keyboard('{ArrowDown}');
    expect(gridEl.getAttribute('aria-activedescendant')).not.toBe(first);
    expect(vh.scrollToIndex).toHaveBeenCalled();
  });

  it('drops aria-activedescendant when the active row is scrolled out of the window', async () => {
    // Window is rows 5..16; the active row (index 0) is NOT rendered, so the
    // pointer must not dangle to an absent DOM id (ARIA contract).
    vh.start = 5;
    render(<Harness />);
    const gridEl = await screen.findByRole('grid');
    act(() => gridEl.focus());
    expect(gridEl).not.toHaveAttribute('aria-activedescendant');
  });
});
