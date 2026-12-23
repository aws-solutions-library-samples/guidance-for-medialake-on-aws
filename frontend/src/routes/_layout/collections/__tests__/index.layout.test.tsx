/**
 * Collections layout contract — the geometry the page depends on, and the sort mapping
 * that keeps a global preference from becoming a 400.
 *
 * Layout assertions are usually not worth writing. These are, because each pins a specific
 * failure that is invisible in a unit test and easy to reintroduce by "tidying" a class
 * list:
 *
 * - `sticky top-20`, not `top-0`. The scroll container `<main>` carries `pt-20` to clear a
 *   FIXED top bar that overlays it, so a panel pinned at `top-0` slides underneath that bar
 *   as soon as the page scrolls.
 * - a viewport-height panel, so it reaches the bottom of the screen instead of ending
 *   wherever the tree's rows happen to stop.
 * - exactly one scroll region inside the panel. The tree virtualizes over the measured
 *   height; adding `overflow-y-auto` to the body as well gives a scrollbar inside a
 *   scrollbar, where the wheel moves whichever one the pointer is over.
 */

import type { ReactElement, ReactNode } from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';

const m = vi.hoisted(() => ({
  sortField: 'relevance' as string,
  filters: [] as Record<string, unknown>[],
  treeProps: {} as Record<string, unknown>,
}));

vi.mock('@/features/navigation-tree/NavigationTree', () => ({
  NavigationTree: (props: Record<string, unknown>) => {
    m.treeProps = props;
    return <div data-testid="navigation-tree" />;
  },
}));

vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
  RequirePermission: ({ children }: { children: ReactNode }) => <>{children}</>,
}));

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { TreePanel } from '@/features/navigation-tree/TreePanel';

// The panel hosts the collections tree, which keeps itself current through a query.
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>
);

beforeEach(() => {
  m.treeProps = {};
  m.filters = [];
});

describe('TreePanel geometry', () => {
  it('fills the row rather than positioning itself', () => {
    // The panel needs no sticky offset, no fixed positioning and no measured geometry: the
    // page is a fixed shell and only the collections scroll, so a panel inside the shell
    // cannot scroll away. Every earlier version of this used one of those mechanisms and
    // each had its own failure — sticky did nothing under a `<main>` that never scrolls, and
    // measured positioning made the panel visibly jump after load as the page settled.
    render(<TreePanel onSelect={vi.fn()} />, { wrapper });
    const panel = screen.getByTestId('collections-tree-panel');
    expect(panel.className).toContain('h-full');
    expect(panel.style.position).toBe('');
    expect(panel.className).not.toContain('sticky');
    expect(panel.className).not.toContain('fixed');
  });

  it('registers no scroll listener, because nothing it depends on scrolls', () => {
    const spy = vi.spyOn(window, 'addEventListener');
    render(<TreePanel onSelect={vi.fn()} />, { wrapper });
    expect(spy.mock.calls.filter(([type]) => type === 'scroll')).toHaveLength(0);
    spy.mockRestore();
  });

  it('gives the tree the panel height instead of a second scroll region', () => {
    render(<TreePanel onSelect={vi.fn()} />, { wrapper });
    expect(m.treeProps.fillHeight).toBe(true);
    const body = screen.getByTestId('navigation-tree').parentElement;
    expect(body?.className).not.toContain('overflow-y-auto');
    // min-h-0 is what lets the flex child shrink so the height is real.
    expect(body?.className).toContain('min-h-0');
  });

  it('collapses to a single reopen control', async () => {
    const { default: userEvent } = await import('@testing-library/user-event');
    const user = userEvent.setup();
    render(<TreePanel onSelect={vi.fn()} />, { wrapper });
    await user.click(screen.getByTestId('tree-collapse-panel'));
    expect(screen.queryByTestId('collections-tree-panel')).not.toBeInTheDocument();
    expect(screen.getByTestId('tree-expand-panel')).toBeInTheDocument();
  });

  it('offers create only when the page owns a create action', () => {
    const { rerender } = render(<TreePanel onSelect={vi.fn()} />, { wrapper });
    expect(screen.queryByTestId('tree-create-root')).not.toBeInTheDocument();
    rerender(<TreePanel onSelect={vi.fn()} onCreate={vi.fn()} />);
    expect(screen.getByTestId('tree-create-root')).toBeInTheDocument();
  });
});

describe('sort field mapping', () => {
  it('never forwards a sort field the collections route rejects', async () => {
    // The sort preference is GLOBAL, so it can hold an asset-only field like `size` or
    // `relevance` set while the user was on /assets. The API now rejects an unsupported
    // sort field, so forwarding it turns a page load into a 400.
    vi.resetModules();
    vi.doMock('@tanstack/react-router', () => ({
      createFileRoute: () => (config: unknown) => config,
      useNavigate: () => vi.fn(),
      useRouterState: () => '/collections',
    }));
    vi.doMock('@/stores/cardPreferencesStore', () => ({
      useSortField: () => m.sortField,
      useSortDirection: () => 'desc',
      useViewMode: () => 'grid',
    }));
    vi.doMock('@/features/collections', () => ({
      useInfiniteCollections: (filters: Record<string, unknown>) => {
        m.filters.push(filters);
        return {
          data: { pages: [] },
          isLoading: false,
          hasNextPage: false,
          isFetchingNextPage: false,
          fetchNextPage: vi.fn(),
        };
      },
      toCollectionCardData: (c: unknown) => c,
      useFavoriteCollectionIds: () => new Set<string>(),
      useCollectionCoverImages: () => ({}),
      useOwnerNames: () => () => undefined,
      useCollectionsTenantLive: () => ({}),
    }));
    vi.doMock('@/features/navigation-tree', () => ({
      TreePanel: () => null,
      useTreeStore: (
        select: (state: { showDeleted: boolean; setShowDeleted: () => void }) => unknown
      ) => select({ showDeleted: false, setShowDeleted: () => undefined }),
    }));
    vi.doMock('@/shared/components/collections/CollectionShowcase', () => ({
      CollectionShowcase: () => null,
    }));
    vi.doMock('@/features/collections/components', () => ({
      CollectionFormDialog: () => null,
      CollectionToolbar: () => null,
    }));

    const { Route } = await import('../index');
    const Page = (Route as unknown as { component: () => ReactElement }).component;

    m.sortField = 'relevance';
    render(<Page />);
    expect(m.filters[m.filters.length - 1]?.sort).toBe('-updatedAt');

    // The route has no asset-count sort any more: it falls back rather than 400.
    m.filters = [];
    m.sortField = 'assetCount';
    render(<Page />);
    expect(m.filters[m.filters.length - 1]?.sort).toBe('-updatedAt');

    m.filters = [];
    m.sortField = 'dateCreated';
    render(<Page />);
    expect(m.filters[m.filters.length - 1]?.sort).toBe('-createdAt');
  });
});
