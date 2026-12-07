/**
 * The contracts that had to hold before the other grids could adopt this one's shape.
 *
 * Each of these was either a type that lied about what the grid did, or a capability
 * the grid withheld so pages worked around it. They are pinned here because the
 * workarounds are the expensive part: nine surfaces hand-rolled error markup, and
 * `'single'` selection silently behaved as multi.
 */

import { render, renderHook, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { DataGrid } from '../components/DataGrid';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef, DataGridFeatures, DataGridStateRenderers } from '../types';

interface Row {
  id: string;
  name: string;
}

const columns: DataGridColumnDef<Row>[] = [
  { id: 'name', accessorKey: 'name', header: 'Name' },
  { id: 'note', accessorKey: 'note', header: 'Note' },
];

const rows: Row[] = [
  { id: '1', name: 'One' },
  { id: '2', name: 'Two' },
  { id: '3', name: 'Three' },
];

function Harness({
  features,
  data = rows,
  error,
  onRetry,
  stateRenderers,
}: {
  features?: DataGridFeatures;
  data?: Row[];
  error?: unknown;
  onRetry?: () => void;
  stateRenderers?: DataGridStateRenderers;
}) {
  const grid = useDataGrid<Row>({
    gridId: 'std',
    columns,
    getRowId: (r) => r.id,
    data,
    features,
    error,
    onRetry,
    stateRenderers,
    'aria-label': 'Std',
  });
  return <DataGrid controller={grid} />;
}

describe("features.selection: 'single'", () => {
  // The type advertised 'single' and the hook only checked truthiness, so a grid asking
  // for one row got multi-select AND a select-all header — a control implying the
  // opposite of the declared intent.
  it('holds one row at a time', async () => {
    const user = userEvent.setup();
    render(<Harness features={{ selection: 'single' }} />);

    const boxes = screen.getAllByRole('checkbox');
    await user.click(boxes[0]);
    expect(boxes[0]).toBeChecked();

    await user.click(screen.getAllByRole('checkbox')[1]);
    const after = screen.getAllByRole('checkbox');
    expect(after[1]).toBeChecked();
    // The first must have been released rather than accumulating.
    expect(after[0]).not.toBeChecked();
  });

  it('offers no select-all, since there is nothing to select all into', () => {
    render(<Harness features={{ selection: 'single' }} />);
    expect(screen.queryByRole('checkbox', { name: /select all/i })).not.toBeInTheDocument();
    // One box per row, and no header box.
    expect(screen.getAllByRole('checkbox')).toHaveLength(rows.length);
  });

  it('still accumulates and offers select-all for multiple', async () => {
    const user = userEvent.setup();
    render(<Harness features={{ selection: 'multiple' }} />);
    expect(screen.getByRole('checkbox', { name: /select all/i })).toBeInTheDocument();

    const boxes = screen.getAllByRole('checkbox');
    await user.click(boxes[1]);
    await user.click(screen.getAllByRole('checkbox')[2]);
    const after = screen.getAllByRole('checkbox');
    expect(after[1]).toBeChecked();
    expect(after[2]).toBeChecked();
  });
});

describe('column visibility without reordering', () => {
  // `hasColumnManager` was `!!features.reordering`, so a page that only wanted to tuck
  // a noisy column away had to accept drag-reordering to get the panel at all.
  it('opens the column manager for columnVisibility alone', async () => {
    const user = userEvent.setup();
    render(<Harness features={{ columnVisibility: true }} />);

    await user.click(screen.getByRole('button', { name: /columns/i }));
    expect(await screen.findByRole('checkbox', { name: /toggle name/i })).toBeInTheDocument();
  });

  it('offers no drag handles when reordering is off', async () => {
    const user = userEvent.setup();
    render(<Harness features={{ columnVisibility: true }} />);

    await user.click(screen.getByRole('button', { name: /columns/i }));
    await screen.findByRole('checkbox', { name: /toggle name/i });
    // A grip the user cannot act on is worse than none.
    expect(screen.queryByRole('button', { name: /reorder/i })).not.toBeInTheDocument();
  });

  it('offers drag handles when reordering is on', async () => {
    const user = userEvent.setup();
    render(<Harness features={{ reordering: true }} />);

    await user.click(screen.getByRole('button', { name: /columns/i }));
    expect(await screen.findByRole('button', { name: /reorder name/i })).toBeInTheDocument();
  });

  it('still implies visibility when reordering is on', async () => {
    // Reordering is only reachable through the same panel, so it must bring the
    // checkboxes with it.
    const user = userEvent.setup();
    render(<Harness features={{ reordering: true }} />);
    await user.click(screen.getByRole('button', { name: /columns/i }));
    expect(await screen.findByRole('checkbox', { name: /toggle name/i })).toBeInTheDocument();
  });

  it('renders no column manager when neither is asked for', () => {
    render(<Harness />);
    expect(screen.queryByRole('button', { name: /columns/i })).not.toBeInTheDocument();
  });
});

describe('stateRenderers.error', () => {
  // Client-mode grids had no way to say "the fetch failed": a failure arrived as an
  // empty array and rendered "No results", so pages returned early with their own
  // markup instead.
  it('reports a client-mode failure instead of calling it empty', () => {
    render(<Harness data={[]} error={new Error('boom')} />);
    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(screen.queryByText(/no results/i)).not.toBeInTheDocument();
  });

  it('still shows the empty state when there is genuinely nothing', () => {
    render(<Harness data={[]} />);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('hands the cause and a retry to a custom renderer', async () => {
    const user = userEvent.setup();
    const onRetry = vi.fn();
    const cause = new Error('backend 503');
    render(
      <Harness
        data={[]}
        error={cause}
        onRetry={onRetry}
        stateRenderers={{
          error: ({ error, retry }) => (
            <div role="alert">
              <span>{(error as Error).message}</span>
              <button type="button" onClick={retry}>
                Try again
              </button>
            </div>
          ),
        }}
      />
    );

    const alert = screen.getByRole('alert');
    // The cause is the point: a generic message cannot say which backend failed.
    expect(within(alert).getByText('backend 503')).toBeInTheDocument();
    await user.click(within(alert).getByRole('button', { name: /try again/i }));
    expect(onRetry).toHaveBeenCalledOnce();
  });

  it('falls back to the built-in error, retry included', async () => {
    const user = userEvent.setup();
    const onRetry = vi.fn();
    render(<Harness data={[]} error={new Error('x')} onRetry={onRetry} />);
    await user.click(screen.getByRole('button', { name: /retry/i }));
    expect(onRetry).toHaveBeenCalledOnce();
  });
});

describe('density is dense by default and not user-adjustable', () => {
  it('defaults every grid to compact', () => {
    const { result } = renderHook(() =>
      useDataGrid<Row>({
        gridId: 'density-default',
        columns,
        getRowId: (r) => r.id,
        data: rows,
        'aria-label': 'T',
      })
    );

    expect(result.current.density).toBe('compact');
  });

  it('lets a grid opt into comfortable in code', () => {
    // The escape hatch for rows that genuinely need the room — the only way to
    // choose, since there is no control and nothing is persisted.
    const { result } = renderHook(() =>
      useDataGrid<Row>({
        gridId: 'density-override',
        columns,
        getRowId: (r) => r.id,
        data: rows,
        initialDensity: 'comfortable',
        'aria-label': 'T',
      })
    );

    expect(result.current.density).toBe('comfortable');
  });

  it('applies the density to the rendered body', () => {
    render(<Harness />);

    // The CSS reads `data-density`, so the state has to reach the DOM.
    expect(document.querySelector('[data-density]')).toHaveAttribute('data-density', 'compact');
  });

  it('exposes no density control in the toolbar', () => {
    // The toggle used to appear whenever a grid set `features.density`. That
    // option is gone, so there is nothing to switch and nothing to render.
    render(<Harness features={{ columnVisibility: true }} />);

    expect(screen.queryByRole('radio', { name: /comfortable/i })).toBeNull();
    expect(screen.queryByRole('radio', { name: /compact/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /density/i })).toBeNull();
  });

  it('offers no programmatic setter either', () => {
    const { result } = renderHook(() =>
      useDataGrid<Row>({
        gridId: 'density-actions',
        columns,
        getRowId: (r) => r.id,
        data: rows,
        'aria-label': 'T',
      })
    );

    expect(result.current.actions).not.toHaveProperty('setDensity');
  });
});
