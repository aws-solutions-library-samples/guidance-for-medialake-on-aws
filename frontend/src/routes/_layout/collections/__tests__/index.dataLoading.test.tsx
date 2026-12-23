/**
 * All Collections page — data-loading contract.
 *
 * These pin two defects found in pre-deployment review, both of which were invisible
 * in a small tenant and would only surface with real data volume:
 *
 * 1. The page used the NON-paginated list hook. `useList` sends no limit, so the route
 *    applied its default of 50 and there was no second page: a tenant with more than
 *    50 collections silently showed 50, with no load-more affordance.
 * 2. The count label reported the loaded page size as though it were the total.
 * 3. Search was undebounced, so every keystroke issued a list request.
 */

import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const m = vi.hoisted(() => ({
  filters: [] as Record<string, unknown>[],
  hasNextPage: false,
  fetchNextPage: vi.fn(),
  items: [] as unknown[],
  navigate: vi.fn(),
  tree: { showDeleted: false, setShowDeleted: vi.fn() },
}));

vi.mock('@tanstack/react-router', () => ({
  createFileRoute: () => (config: unknown) => config,
  useNavigate: () => m.navigate,
  // The page reads the pathname to highlight the open collection in the tree, which moved
  // here from the layout route.
  useRouterState: () => '/collections',
}));

// The tree is a sibling of the showcase now; it has its own tests and pulls in Arborist.
vi.mock('@/features/navigation-tree', () => ({
  TreePanel: () => <div data-testid="tree-panel" />,
  // The page reads "show deleted" from the tree's store and hands it to the filters.
  useTreeStore: (select: (state: typeof m.tree) => unknown) => select(m.tree),
}));

vi.mock('@/features/collections', async () => {
  const mappers = await vi.importActual<
    typeof import('@/features/collections/mappers/collectionSummary')
  >('@/features/collections/mappers/collectionSummary');
  return {
    toCollectionCardData: mappers.toCollectionCardData,
    useInfiniteCollections: (filters: Record<string, unknown>) => {
      m.filters.push(filters);
      return {
        data: { pages: [{ data: { items: m.items } }] },
        isLoading: false,
        hasNextPage: m.hasNextPage,
        isFetchingNextPage: false,
        fetchNextPage: m.fetchNextPage,
      };
    },
    useFavoriteCollectionIds: () => new Set<string>(),
    useCollectionCoverImages: () => ({}),
    useOwnerNames: () => () => undefined,
    useCollectionsTenantLive: () => ({}),
  };
});

vi.mock('@/shared/components/collections/CollectionShowcase', () => ({
  CollectionShowcase: (props: { hasNextPage?: boolean; onLoadMore?: () => void }) => (
    <div
      data-testid="showcase"
      data-has-next={String(props.hasNextPage ?? false)}
      data-has-loadmore={String(typeof props.onLoadMore === 'function')}
    />
  ),
}));

vi.mock('@/features/collections/components', () => ({
  CollectionFormDialog: () => null,
  CollectionToolbar: (props: {
    className?: string;
    search: string;
    onSearchChange: (v: string) => void;
    resultCount?: number;
    resultCountIsPartial?: boolean;
    showDeleted?: boolean;
    onShowDeletedChange?: (show: boolean) => void;
  }) => (
    <div data-testid="toolbar" className={props.className}>
      <button
        type="button"
        data-testid="show-deleted"
        data-on={String(props.showDeleted ?? false)}
        onClick={() => props.onShowDeletedChange?.(!props.showDeleted)}
      />
      <input
        aria-label="search"
        value={props.search}
        onChange={(e) => props.onSearchChange(e.target.value)}
      />
      <span data-testid="count">{props.resultCount ?? ''}</span>
      <span data-testid="partial">{String(props.resultCountIsPartial ?? false)}</span>
    </div>
  ),
}));

vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

import { makeCollection } from '@/features/collections/__tests__/fixtures';
import { Route } from '../index';

const Page = (Route as unknown as { component: () => React.ReactElement }).component;

beforeEach(() => {
  m.filters = [];
  m.hasNextPage = false;
  m.fetchNextPage.mockReset();
  m.tree.showDeleted = false;
  m.tree.setShowDeleted.mockReset();
  m.items = [
    makeCollection({ id: 'c-1', name: 'One' }),
    makeCollection({ id: 'c-2', name: 'Two' }),
  ];
});

describe('AllCollectionsPage header', () => {
  it('links to collection types administration', async () => {
    const user = userEvent.setup();
    m.navigate.mockReset();
    render(<Page />);
    await user.click(screen.getByTestId('manage-collection-types'));
    expect(m.navigate).toHaveBeenCalledWith({ to: '/collections/types' });
  });

  it('puts both actions in one group that sits under the title on a narrow screen', () => {
    // Beside the title they do not fit at phone width: the title ran under the first
    // button and Create was cut off. The header stacks until `sm`, then is one row.
    render(<Page />);
    const actions = screen.getByTestId('collections-header-actions');
    expect(actions).toContainElement(screen.getByTestId('manage-collection-types'));
    expect(actions).toContainElement(screen.getByTestId('create-collection'));
    expect(actions).toHaveClass('flex-wrap');

    const header = actions.parentElement as HTMLElement;
    expect(header).toHaveClass('flex-col', 'sm:flex-row');
    expect(header).toContainElement(screen.getByRole('heading', { level: 1 }));
  });
});

describe('AllCollectionsPage show deleted', () => {
  it('hands the tree flag to the filters and writes a change back to the tree', async () => {
    const user = userEvent.setup();
    m.tree.showDeleted = true;
    render(<Page />);

    // The control moved out of the tree; the tree still owns the flag it draws from.
    expect(screen.getByTestId('show-deleted')).toHaveAttribute('data-on', 'true');
    await user.click(screen.getByTestId('show-deleted'));
    expect(m.tree.setShowDeleted).toHaveBeenCalledWith(false);
  });
});

describe('AllCollectionsPage data loading', () => {
  it('wires pagination through to the showcase', () => {
    m.hasNextPage = true;
    render(<Page />);
    const showcase = screen.getByTestId('showcase');
    // Without these the page can only ever show the first server page.
    expect(showcase).toHaveAttribute('data-has-next', 'true');
    expect(showcase).toHaveAttribute('data-has-loadmore', 'true');
  });

  it('marks the count as partial while pages remain', () => {
    m.hasNextPage = true;
    render(<Page />);
    // "50 collections" when 200 exist is simply wrong.
    expect(screen.getByTestId('partial')).toHaveTextContent('true');
  });

  it('reports an exact count once everything is loaded', () => {
    m.hasNextPage = false;
    render(<Page />);
    expect(screen.getByTestId('partial')).toHaveTextContent('false');
    expect(screen.getByTestId('count')).toHaveTextContent('2');
  });

  it('debounces search rather than querying on every keystroke', async () => {
    const user = userEvent.setup();
    render(<Page />);

    await user.type(screen.getByLabelText('search'), 'market');

    // Typing is finished but the debounce has not elapsed: the query has not yet seen
    // the term. Undebounced, each character would already have issued a request.
    expect(m.filters.filter((f) => f.search === 'market').length).toBe(0);

    await waitFor(
      () => expect(m.filters.filter((f) => f.search === 'market').length).toBeGreaterThan(0),
      { timeout: 3000 }
    );

    // One settled search reached the query, not one per character.
    const searched = m.filters
      .map((f) => f.search)
      .filter((v): v is string => typeof v === 'string' && v.length > 0);
    expect(new Set(searched)).toEqual(new Set(['market']));
  });
});

describe('the page shell scrolls only the collections', () => {
  /**
   * The user-visible symptoms this pins, all of which came from ONE cause — a `flex-1`
   * content row with no `min-h-0`, which refuses to shrink below its content, grows the
   * shell, and pushes the scroll onto the document:
   *
   * - the page moved when there was nothing to scroll
   * - the header and control bar scrolled away with the collections
   * - the tree shifted position shortly after load, because everything keeping it in view
   *   was measured against a page whose height was still settling
   */
  it('puts the collections in a scroll region and leaves the chrome outside it', () => {
    render(<Page />);
    const region = screen.getByTestId('collections-scroll-region');
    expect(region.className).toContain('overflow-y-auto');
    // The grid is inside it...
    expect(region.contains(screen.getByTestId('showcase'))).toBe(true);
    // ...and the chrome is not, which is what keeps the header and controls fixed.
    expect(region.contains(screen.getByTestId('toolbar'))).toBe(false);
    expect(region.contains(screen.getByRole('heading', { level: 1 }))).toBe(false);
  });

  it('bounds the shell so it cannot grow the page', () => {
    render(<Page />);
    const shell = screen.getByTestId('collections-scroll-region').closest('.overflow-hidden');
    expect(shell?.className).toContain('overflow-hidden');
    // An explicit viewport-derived height, not h-full: `<main>` has no definite height of
    // its own, so h-full resolves to "as tall as my content" and the shell grows.
    expect(shell?.className).toContain('h-[calc(100vh-6rem)]');
  });

  it('keeps the row able to shrink, which is what stops the document scrolling', () => {
    render(<Page />);
    const row = screen.getByTestId('collections-scroll-region').parentElement;
    expect(row?.className).toContain('min-h-0');
    expect(screen.getByTestId('toolbar').className).toContain('shrink-0');
  });
});
