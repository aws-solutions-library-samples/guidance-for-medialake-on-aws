/**
 * Header alignment for `meta.align` — the shared-primitive regression guard.
 *
 * `meta.align` never aligned a HEADER: `.dg-th { text-align: left }` outranked
 * the utility class `alignClass()` adds (equal specificity, and data-grid.css is
 * imported after the utilities), and the `.dg-th-inner` fallback was
 * `inline-flex`, so its `justify-content` had nothing to move. Fixing it touched
 * all eight grids that declare `meta.align`, four of which had no assertions on
 * header alignment at all.
 *
 * Two kinds of assertion, deliberately:
 *
 * 1. DOM contract (both render paths) — the header carries the alignment
 *    utility, the inner span carries the matching justify class, and the
 *    exact-centering spacer is marked only where it applies. jsdom resolves no
 *    layout, so these pin the wiring the stylesheet depends on.
 * 2. Stylesheet contract — the two declarations that make the wiring do
 *    anything (`display: flex`, not `inline-flex`; and the mirror spacer) are
 *    asserted against the CSS source read from disk, because a component test
 *    cannot observe them (and `css: false` in the vitest config means a CSS
 *    import resolves to nothing).
 */

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { DataGrid } from '../components/DataGrid';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef } from '../types';

// jsdom has no layout, so the real virtualizer renders 0 rows. Mock it to a
// fixed window so the virtualized HEADER renders and can be asserted (the same
// approach VirtualBody.test.tsx uses). Inert for the non-virtualized cases.
vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: () => ({
    getTotalSize: () => 100,
    getVirtualItems: () => [{ index: 0, start: 0, size: 44, key: 0 }],
    scrollToIndex: vi.fn(),
    measureElement: () => {},
  }),
}));

interface Row {
  id: string;
  name: string;
  count: number;
  state: string;
}

const rows: Row[] = [
  { id: 'a', name: 'Ann', count: 2, state: 'ok' },
  { id: 'b', name: 'Zed', count: 11, state: 'bad' },
];

const columns: DataGridColumnDef<Row>[] = [
  { id: 'name', accessorKey: 'name', header: 'Name' },
  { id: 'count', accessorKey: 'count', header: 'Count', meta: { align: 'right' } },
  { id: 'state', accessorKey: 'state', header: 'State', meta: { align: 'center' } },
  // Centered and NOT sortable: the exact-centering baseline the sortable
  // centered column has to match.
  {
    id: 'fixed',
    accessorKey: 'state',
    header: 'Fixed',
    enableSorting: false,
    meta: { align: 'center' },
  },
];

// The virtualized path is selected by the row count crossing
// `virtualizationThreshold`, so it needs a longer list than the RAC-path cases.
const manyRows: Row[] = Array.from({ length: 20 }, (_, i) => ({
  id: String(i),
  name: `Item ${i}`,
  count: i,
  state: i % 2 ? 'ok' : 'bad',
}));

function Harness({ virtualized = false }: { virtualized?: boolean }) {
  const grid = useDataGrid<Row>({
    gridId: 'align-test',
    columns,
    getRowId: (r) => r.id,
    data: virtualized ? manyRows : rows,
    'aria-label': 'Aligned grid',
    ...(virtualized ? { virtualizationThreshold: 5 } : {}),
  });
  return <DataGrid controller={grid} />;
}

const header = (name: string) => screen.getByRole('columnheader', { name });
const inner = (name: string) => header(name).querySelector('.dg-th-inner');

describe('meta.align on headers (RAC table path)', () => {
  it('applies the alignment utility to the header cell itself', () => {
    render(<Harness />);
    expect(header('Name').className).toContain('text-left');
    expect(header('Count').className).toContain('text-right');
    expect(header('State').className).toContain('text-center');
  });

  it('applies the matching justify class to the header inner', () => {
    render(<Harness />);
    expect(inner('Name')?.className).not.toContain('dg-th-end');
    expect(inner('Name')?.className).not.toContain('dg-th-center');
    expect(inner('Count')?.className).toContain('dg-th-end');
    expect(inner('State')?.className).toContain('dg-th-center');
  });

  it('marks a centered SORTABLE header for exact centering', () => {
    render(<Harness />);
    // Sortable + centered: the chevron would otherwise be centred as part of the
    // group, pushing the label off centre.
    expect(inner('State')).toHaveAttribute('data-sort-affordance', 'true');
    // Not sortable: nothing trails the label, so no spacer must be added.
    expect(inner('Fixed')).not.toHaveAttribute('data-sort-affordance');
    // Left/right alignments are unaffected by the spacer mechanism.
    expect(inner('Count')).toHaveAttribute('data-sort-affordance', 'true');
  });

  it('aligns the body cells to match their header', () => {
    render(<Harness />);
    const cells = screen.getAllByRole('gridcell');
    expect(cells.some((c) => c.className.includes('text-right'))).toBe(true);
    expect(cells.some((c) => c.className.includes('text-center'))).toBe(true);
  });
});

describe('meta.align on headers (virtualized path)', () => {
  // The virtualized body is lazy-loaded behind Suspense, so the first paint is
  // the loading fallback — await the header before asserting.
  it('applies the alignment utility and justify class', async () => {
    render(<Harness virtualized />);
    await screen.findByRole('columnheader', { name: 'Count' });
    expect(header('Count').className).toContain('text-right');
    expect(inner('Count')?.className).toContain('dg-th-end');
    expect(header('State').className).toContain('text-center');
    expect(inner('State')?.className).toContain('dg-th-center');
  });

  it('marks a centered sortable header for exact centering', async () => {
    render(<Harness virtualized />);
    await screen.findByRole('columnheader', { name: 'State' });
    expect(inner('State')).toHaveAttribute('data-sort-affordance', 'true');
    expect(inner('Fixed')).not.toHaveAttribute('data-sort-affordance');
  });
});

describe('data-grid.css header-alignment declarations', () => {
  // Read from disk, not via an import: the vitest config sets `css: false`, so a
  // CSS import (even `?raw`) resolves to an empty module. Tests run from
  // frontend/, so the repo-relative path is stable. `process` is the Node-side
  // test runner's, not browser code.
  // eslint-disable-next-line no-undef
  const testCwd = process.cwd();
  const css = readFileSync(
    resolve(testCwd, 'src/shared/components/ui/data-grid/styles/data-grid.css'),
    'utf8'
  );

  const block = (selector: string) => {
    const start = css.indexOf(selector);
    expect(start, `${selector} not found in data-grid.css`).toBeGreaterThan(-1);
    const open = css.indexOf('{', start);
    return css.slice(open, css.indexOf('}', open));
  };

  it('.dg-th-inner is flex, not inline-flex', () => {
    // An inline-flex box shrink-wraps its content, so `justify-content` has no
    // free space to distribute and BOTH centre and end alignment are inert.
    // This is the declaration the original bug turned on.
    const rule = block('.dg-th-inner {');
    expect(rule).toContain('display: flex');
    expect(rule).not.toContain('inline-flex');
  });

  it('declares justify-content for the end and center variants', () => {
    expect(block('.dg-th-inner.dg-th-end {')).toContain('justify-content: flex-end');
    expect(block('.dg-th-inner.dg-th-center {')).toContain('justify-content: center');
  });

  it('adds a mirror spacer so a centered sortable label is exactly centered', () => {
    const rule = block(".dg-th-inner.dg-th-center[data-sort-affordance='true']::before");
    expect(rule).toContain('content:');
    expect(rule).toContain('flex: none');
    // Same width as the chevron; with the flex gap on both sides of the label
    // this puts the label on the cell's centre line.
    expect(rule).toContain('--dg-sort-icon-size');
  });
});
