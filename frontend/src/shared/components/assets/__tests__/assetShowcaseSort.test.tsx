/**
 * AssetShowcase stable sorting — rendered cards never move.
 *
 * Locks in:
 * 1. Already-rendered cards NEVER move while pages stream in — new items
 *    append at the end (sorted among themselves)
 * 2. The append-only order persists after loading finishes — no deferred
 *    "settle" reshuffle (that was the live-shuffle bug)
 * 3. Changing the sort preference reorders immediately (user intent)
 *
 * Tested through the AssetShowcase's rendered card order (list view of the
 * grid engine renders items in order).
 */

import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, cleanup, act } from '@testing-library/react';
import type { AssetCardData } from '@/shared/components/cards';

// Mocks — isolate the sort pipeline from data fetching, router and viewer.

vi.mock('@/features/me/hooks/useFavoriteStatus', () => ({
  useFavoriteStatus: () => ({
    favoriteIds: new Set(),
    isFavorite: () => false,
    isKnown: () => true,
    isLoading: false,
  }),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
}));

vi.mock('@/features/me/api/meHooks', () => ({
  useFavorites: () => ({ data: [] }),
}));

vi.mock('@/shared/components/cards/status/useAssetStatusLive', () => ({
  useAssetStatusLive: () => ({ isLive: false }),
}));

vi.mock('@/shared/components/cards/actions/useAssetCardActions', () => ({
  useAssetCardActions: () => ({
    getActions: () => [],
    dialogs: null,
  }),
}));

let mockViewMode = 'grid';
vi.mock('@/stores/cardPreferencesStore', () => ({
  useViewMode: () => mockViewMode,
  useSortField: () => mockSortField,
  useSortDirection: () => 'asc',
}));
let mockSortField = 'name';

// Replace the virtual grids with a plain ordered list so the test reads
// card order without a real scroll container.
vi.mock('@/shared/components/cards', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('@/shared/components/cards');
  return {
    ...actual,
    CardConfigProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
    CardGridSkeleton: () => <div data-testid="skeleton" />,
    VirtualCardGrid: ({ items }: { items: AssetCardData[] }) => (
      <ol data-testid="order">
        {items.map((i) => (
          <li key={i.id}>{i.id}</li>
        ))}
      </ol>
    ),
    VirtualCardList: ({ items }: { items: AssetCardData[] }) => (
      <ol data-testid="order">
        {items.map((i) => (
          <li key={i.id}>{i.id}</li>
        ))}
      </ol>
    ),
  };
});

import { AssetShowcase } from '../AssetShowcase';

function makeAsset(id: string, filename: string): AssetCardData {
  return {
    id,
    filename,
    fileType: 'Image',
    dateCreated: 'Jan 1, 2025',
    dateModified: 'Jan 2, 2025',
    type: 'image',
    tags: [],
  };
}

function renderedOrder(): string[] {
  return Array.from(screen.getByTestId('order').querySelectorAll('li')).map(
    (li) => li.textContent ?? ''
  );
}

const PAGE_1 = [makeAsset('m1', 'mango'), makeAsset('z1', 'zebra')];
// Page 2 items sort BEFORE page 1 items by name — the interleave case.
const PAGE_2 = [...PAGE_1, makeAsset('a1', 'apple'), makeAsset('b1', 'banana')];

beforeEach(() => {
  vi.useFakeTimers();
  mockSortField = 'name';
  mockViewMode = 'grid';
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('AssetShowcase stable sort', () => {
  it('pins rendered cards during a pagination burst and appends new items', () => {
    const { rerender } = render(
      <AssetShowcase assets={PAGE_1} screenContext="assets" hasNextPage isFetchingNextPage />
    );
    // First page renders sorted.
    expect(renderedOrder()).toEqual(['m1', 'z1']);
    // Adopt page 1 as the committed order (commit point 1 effect).
    act(() => {});

    // Page 2 arrives while still fetching: apple/banana sort BEFORE mango,
    // but existing cards must NOT move — new items append.
    rerender(
      <AssetShowcase assets={PAGE_2} screenContext="assets" hasNextPage isFetchingNextPage />
    );
    expect(renderedOrder()).toEqual(['m1', 'z1', 'a1', 'b1']);
  });

  it('NEVER reshuffles after fetching settles (the live-shuffle bug)', () => {
    const { rerender } = render(
      <AssetShowcase assets={PAGE_1} screenContext="assets" hasNextPage isFetchingNextPage />
    );
    act(() => {});
    rerender(
      <AssetShowcase assets={PAGE_2} screenContext="assets" hasNextPage isFetchingNextPage />
    );
    expect(renderedOrder()).toEqual(['m1', 'z1', 'a1', 'b1']);

    // Fetching stops → the append-only order STAYS. No deferred re-sort.
    rerender(
      <AssetShowcase
        assets={PAGE_2}
        screenContext="assets"
        hasNextPage={false}
        isFetchingNextPage={false}
      />
    );
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    expect(renderedOrder()).toEqual(['m1', 'z1', 'a1', 'b1']);
  });

  it('does not reorder on unrelated re-renders after settling', () => {
    const { rerender } = render(<AssetShowcase assets={PAGE_2} screenContext="assets" />);
    act(() => {
      vi.advanceTimersByTime(300);
    });
    const settled = renderedOrder();
    rerender(<AssetShowcase assets={PAGE_2} screenContext="assets" />);
    expect(renderedOrder()).toEqual(settled);
  });

  it('does not reorder when item identities churn (WS patches / favorites merge)', () => {
    const { rerender } = render(
      <AssetShowcase assets={PAGE_2} screenContext="assets" hasNextPage isFetchingNextPage />
    );
    act(() => {});
    const before = renderedOrder();

    // Same ids, brand-new array + object identities (what a cache patch or
    // favorites merge produces) — order must not change.
    const churned = PAGE_2.map((a) => ({ ...a }));
    rerender(
      <AssetShowcase
        assets={churned}
        screenContext="assets"
        hasNextPage={false}
        isFetchingNextPage={false}
      />
    );
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    expect(renderedOrder()).toEqual(before);
  });

  it('an explicit sort change reorders immediately', () => {
    const { rerender } = render(
      <AssetShowcase assets={PAGE_2} screenContext="assets" hasNextPage isFetchingNextPage />
    );
    act(() => {});
    expect(renderedOrder()).toEqual(['a1', 'b1', 'm1', 'z1']);

    // User flips the sort dropdown mid-load: reorder NOW (user intent).
    mockSortField = 'type';
    rerender(
      <AssetShowcase assets={PAGE_2} screenContext="assets" hasNextPage isFetchingNextPage />
    );
    act(() => {});
    // type is identical for all → stable server order under the new key.
    expect(renderedOrder()).toEqual(['m1', 'z1', 'a1', 'b1']);
  });
});

describe('AssetShowcase serverOrdered', () => {
  it('renders in the order given, ignoring the client sort preference', () => {
    // Name-ascending would be apple, banana, mango, zebra.
    const serverOrder = [
      makeAsset('z1', 'zebra'),
      makeAsset('a1', 'apple'),
      makeAsset('m1', 'mango'),
      makeAsset('b1', 'banana'),
    ];
    render(<AssetShowcase assets={serverOrder} screenContext="assets" serverOrdered />);
    expect(renderedOrder()).toEqual(['z1', 'a1', 'm1', 'b1']);
  });

  it('appends later pages exactly as the server returned them', () => {
    const first = [makeAsset('z1', 'zebra'), makeAsset('m1', 'mango')];
    const { rerender } = render(
      <AssetShowcase assets={first} screenContext="assets" serverOrdered hasNextPage />
    );
    rerender(
      <AssetShowcase
        assets={[...first, makeAsset('b1', 'banana'), makeAsset('a1', 'apple')]}
        screenContext="assets"
        serverOrdered
      />
    );
    expect(renderedOrder()).toEqual(['z1', 'm1', 'b1', 'a1']);
  });

  it('still de-duplicates a row that two pages both returned', () => {
    const page = [makeAsset('z1', 'zebra'), makeAsset('z1', 'zebra'), makeAsset('a1', 'apple')];
    render(<AssetShowcase assets={page} screenContext="assets" serverOrdered />);
    expect(renderedOrder()).toEqual(['z1', 'a1']);
  });
});
