/**
 * Data Grid — infinite scroll (auto-load) tests.
 *
 * Covers the non-virtualized path (IntersectionObserver marker) and the footer's
 * behaviour when auto-loading replaces the Load-more press. The virtualized
 * path's range trigger is covered in `use-auto-load.test.ts` (jsdom reports zero
 * layout, so a real virtualizer renders no rows here).
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DataGrid } from '../components/DataGrid';
import { useDataGrid } from '../use-data-grid';
import type { DataGridColumnDef, ServerAdapter } from '../types';

interface Row {
  id: string;
  name: string;
}

const columns: DataGridColumnDef<Row>[] = [{ id: 'name', accessorKey: 'name', header: 'Name' }];
const someRows: Row[] = [
  { id: 'a', name: 'Ann' },
  { id: 'b', name: 'Bob' },
];

function makeServer(overrides: Partial<ServerAdapter<Row>> = {}): ServerAdapter<Row> {
  return {
    rows: someRows,
    isLoading: false,
    isFetchingNextPage: false,
    hasMore: false,
    fetchNextPage: vi.fn(),
    isError: false,
    refetch: vi.fn(),
    ...overrides,
  };
}

function Harness({
  server,
  infiniteScroll = true,
}: {
  server: ServerAdapter<Row>;
  infiniteScroll?: boolean;
}) {
  const grid = useDataGrid<Row>({
    gridId: 't',
    columns,
    getRowId: (r) => r.id,
    server,
    infiniteScroll,
    'aria-label': 'People',
  });
  return <DataGrid controller={grid} />;
}

//
// jsdom has no IntersectionObserver. The stub records the observed node and
// exposes a trigger so a test can decide WHEN the marker comes into view.

let triggerIntersect: ((isIntersecting: boolean) => void) | null = null;
let observedCount = 0;
let disconnectCount = 0;

// `IntersectionObserverCallback` is a DOM *type*, which `no-undef` reads as an
// undefined identifier — spell the signature out instead.
type IntersectCallback = (entries: IntersectionObserverEntry[]) => void;

class MockIntersectionObserver {
  private callback: IntersectCallback;
  constructor(callback: IntersectCallback) {
    this.callback = callback;
    triggerIntersect = (isIntersecting: boolean) =>
      this.callback([{ isIntersecting } as IntersectionObserverEntry]);
  }
  observe() {
    observedCount += 1;
  }
  disconnect() {
    disconnectCount += 1;
  }
  unobserve() {}
  takeRecords(): IntersectionObserverEntry[] {
    return [];
  }
  root = null;
  rootMargin = '';
  thresholds = [];
}

beforeEach(() => {
  triggerIntersect = null;
  observedCount = 0;
  disconnectCount = 0;
  vi.stubGlobal('IntersectionObserver', MockIntersectionObserver);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('DataGrid — infinite scroll (non-virtualized body)', () => {
  it('fetches the next page when the marker scrolls into view', () => {
    const fetchNextPage = vi.fn();
    render(<Harness server={makeServer({ hasMore: true, fetchNextPage })} />);

    expect(observedCount).toBe(1);
    expect(fetchNextPage).not.toHaveBeenCalled();

    triggerIntersect?.(true);
    expect(fetchNextPage).toHaveBeenCalledOnce();
  });

  it('does not fetch while the marker is out of view', () => {
    const fetchNextPage = vi.fn();
    render(<Harness server={makeServer({ hasMore: true, fetchNextPage })} />);

    triggerIntersect?.(false);
    expect(fetchNextPage).not.toHaveBeenCalled();
  });

  it('does not fetch when there are no more pages', () => {
    const fetchNextPage = vi.fn();
    render(<Harness server={makeServer({ hasMore: false, fetchNextPage })} />);

    triggerIntersect?.(true);
    expect(fetchNextPage).not.toHaveBeenCalled();
  });

  it('does not stack requests while a page is already in flight', () => {
    const fetchNextPage = vi.fn();
    render(
      <Harness server={makeServer({ hasMore: true, isFetchingNextPage: true, fetchNextPage })} />
    );

    triggerIntersect?.(true);
    triggerIntersect?.(true);
    expect(fetchNextPage).not.toHaveBeenCalled();
  });

  it('does not auto-retry a failed page (that would spin) — the retry stays explicit', async () => {
    const fetchNextPage = vi.fn();
    const refetch = vi.fn();
    render(
      <Harness server={makeServer({ hasMore: true, isError: true, fetchNextPage, refetch })} />
    );

    triggerIntersect?.(true);
    expect(fetchNextPage).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(refetch).toHaveBeenCalledOnce();
  });

  it('renders no marker when infinite scroll is off', () => {
    render(<Harness infiniteScroll={false} server={makeServer({ hasMore: true })} />);
    expect(observedCount).toBe(0);
    expect(screen.getByRole('button', { name: /load more/i })).toBeVisible();
  });

  it('disconnects the observer on unmount', () => {
    const { unmount } = render(<Harness server={makeServer({ hasMore: true })} />);
    unmount();
    expect(disconnectCount).toBeGreaterThan(0);
  });
});

describe('DataGrid — infinite scroll footer', () => {
  it('keeps the load button focusable but visually collapsed (keyboard fallback)', () => {
    // Auto-loading is scroll-driven; a keyboard-only user who never scrolls the
    // body still needs a way to advance, so the control stays in the a11y tree.
    // The collapsing is CSS (`.dg-loadmore-fallback` + :focus-within) because the
    // button's own padding utilities beat a `sr-only` class.
    render(<Harness server={makeServer({ hasMore: true })} />);
    const button = screen.getByRole('button', { name: /load more/i });
    expect(button).toBeInTheDocument();
    expect(button.closest('.dg-loadmore-fallback')).not.toBeNull();
  });

  it('still advances the list when that fallback button is pressed', async () => {
    const fetchNextPage = vi.fn();
    render(<Harness server={makeServer({ hasMore: true, fetchNextPage })} />);
    await userEvent.click(screen.getByRole('button', { name: /load more/i }));
    expect(fetchNextPage).toHaveBeenCalledOnce();
  });

  it('reports progress instead of a button while auto-loading', () => {
    render(<Harness server={makeServer({ hasMore: true, isFetchingNextPage: true })} />);
    // The footer strip itself announces progress (the spinner inside carries its
    // own status role, hence the specific query).
    expect(screen.getByText(/loading more/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /load more/i })).toBeNull();
  });

  it('renders nothing at all once there is nothing more to load', () => {
    // No end-of-list marker, and no collapsed focusable fallback either: with no
    // next page there is nothing for a keyboard user to advance to.
    render(<Harness server={makeServer({ hasMore: false })} />);
    expect(screen.queryByText(/end of list/i)).toBeNull();
    expect(document.querySelector('.dg-loadmore')).toBeNull();
  });
});
