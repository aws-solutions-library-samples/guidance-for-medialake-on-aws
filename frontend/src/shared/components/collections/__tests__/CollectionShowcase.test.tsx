/**
 * CollectionShowcase — view-mode branching and the decisions behind it.
 *
 * The point of these tests is that every view mode reaches a real card family. Before
 * the showcase existed, the collections page rendered one family in a plain CSS grid
 * and `CompactCollectionCard` was unreachable from it — a component with tests, passing,
 * that no user could ever see.
 */

import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import type { CollectionCardData } from '@/shared/components/cards';

const m = vi.hoisted(() => ({ viewMode: 'grid' as string, navigate: vi.fn() }));

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => m.navigate,
}));

vi.mock('@/stores/cardPreferencesStore', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/stores/cardPreferencesStore')>();
  return { ...actual, useViewMode: () => m.viewMode };
});

// The grids virtualize against a measured viewport, which jsdom reports as 0 —
// nothing would render. Render every item instead so the branch is observable.
vi.mock('@/shared/components/cards/grid/VirtualCardGrid', () => ({
  VirtualCardGrid: ({
    items,
    renderCard,
    variant,
  }: {
    items: CollectionCardData[];
    renderCard: (i: CollectionCardData, onPress: () => void) => React.ReactNode;
    variant?: string;
  }) => (
    <div data-testid="virtual-grid" data-variant={variant ?? 'full'}>
      {items.map((i) => (
        <div key={i.id}>{renderCard(i, () => {})}</div>
      ))}
    </div>
  ),
}));

vi.mock('@/shared/components/cards/grid/VirtualCardList', () => ({
  VirtualCardList: ({
    items,
    renderCard,
  }: {
    items: CollectionCardData[];
    renderCard: (i: CollectionCardData, onPress: () => void) => React.ReactNode;
  }) => (
    <div data-testid="virtual-list">
      {items.map((i) => (
        <div key={i.id}>{renderCard(i, () => {})}</div>
      ))}
    </div>
  ),
}));

vi.mock('@/shared/components/ui/data-grid', () => ({
  DataGrid: () => <div data-testid="data-grid" />,
  useDataGrid: (config: Record<string, unknown>) => ({ config }),
}));

vi.mock('@/shared/components/cards/actions/useCollectionCardActions', () => ({
  useCollectionCardActions: () => ({ getActions: () => [], dialogs: null }),
}));

import { CollectionShowcase } from '../CollectionShowcase';

const collection = (id: string, over: Partial<CollectionCardData> = {}): CollectionCardData => ({
  id,
  name: `Collection ${id}`,
  assetCount: 3,
  subCollectionCount: 0,
  isShared: false,
  isFavorite: false,
  owner: { id: 'u-1', name: 'Ana' },
  createdAt: '2026-01-01T00:00:00Z',
  updatedAt: '2026-01-02T00:00:00Z',
  ...over,
});

beforeEach(() => {
  m.viewMode = 'grid';
  m.navigate.mockReset();
});

describe('CollectionShowcase', () => {
  it('renders the full card in grid view', () => {
    render(<CollectionShowcase collections={[collection('a')]} screenContext="collections" />);
    expect(screen.getByTestId('virtual-grid')).toHaveAttribute('data-variant', 'full');
    expect(screen.getByTestId('collection-card')).toBeInTheDocument();
  });

  it('renders the compact card in grid-compact view', () => {
    // This mode had no route to it at all before the showcase.
    m.viewMode = 'grid-compact';
    render(<CollectionShowcase collections={[collection('a')]} screenContext="collections" />);
    expect(screen.getByTestId('virtual-grid')).toHaveAttribute('data-variant', 'compact');
    expect(screen.getByTestId('compact-collection-card')).toBeInTheDocument();
  });

  it('renders a horizontal card in list view', () => {
    m.viewMode = 'list';
    render(<CollectionShowcase collections={[collection('a')]} screenContext="collections" />);
    expect(screen.getByTestId('virtual-list')).toBeInTheDocument();
    // The horizontal layout is a row, not a column.
    expect(screen.getByTestId('collection-card').className).toContain('flex-row');
  });

  it('renders the table in table view', () => {
    m.viewMode = 'table';
    render(<CollectionShowcase collections={[collection('a')]} screenContext="collections" />);
    expect(screen.getByTestId('data-grid')).toBeInTheDocument();
  });

  it('shows a skeleton while loading rather than an empty state', () => {
    render(<CollectionShowcase collections={[]} screenContext="collections" isLoading />);
    // An empty state during loading reads as "you have no collections", which is a lie.
    expect(screen.queryByTestId('collections-empty')).not.toBeInTheDocument();
  });

  it('distinguishes "nothing matches" from "nothing exists"', () => {
    render(
      <CollectionShowcase
        collections={[]}
        screenContext="collections"
        emptyMessage="No matches for that search"
      />
    );
    expect(screen.getByTestId('collections-empty')).toHaveTextContent('No matches for that search');
  });

  it('deduplicates by id, since a repeat would collide as a React key', () => {
    render(
      <CollectionShowcase
        collections={[collection('a'), collection('a'), collection('b')]}
        screenContext="collections"
      />
    );
    expect(screen.getAllByTestId('collection-card')).toHaveLength(2);
  });

  it('does not offer selection, which nothing consumes for collections', () => {
    render(<CollectionShowcase collections={[collection('a')]} screenContext="collections" />);
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  });
});
