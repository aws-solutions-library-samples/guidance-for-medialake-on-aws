/**
 * CollectionDetailRoute.
 *
 * The behaviours worth pinning all come from the data shape rather than styling:
 *
 * * the API returns membership REFERENCES, so display data is resolved
 *   separately — and an asset that cannot be resolved must be labelled, not
 *   rendered as a broken tile;
 * * rules only exist for dynamic/hybrid collections;
 * * write affordances follow the server-computed `permissions` block;
 * * deleting the collection you are looking at has to navigate away.
 */

import { describe, expect, it, vi, beforeEach } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';

const m = vi.hoisted(() => ({
  collection: null as unknown,
  assets: [] as unknown[],
  children: [] as unknown[],
  ancestors: [] as unknown[],
  members: [] as unknown[],
  rules: [] as unknown[],
  enrich: { byItemId: new Map(), unavailableIds: new Set<string>(), isEnriching: false },
  navigate: vi.fn(),
  removeAsset: vi.fn(),
}));

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => m.navigate,
  Link: ({ children }: { children: ReactNode }) => <a href="#">{children}</a>,
  createFileRoute: () => () => ({}),
}));

vi.mock('../api', () => ({
  useCollection: () => ({ data: m.collection, isLoading: false }),
  useCollectionAncestors: () => ({ data: m.ancestors }),
  useCollectionItems: () => ({ data: m.assets, isLoading: false }),
  useCollectionChildren: () => ({ data: m.children }),
  useCollectionMembers: () => ({ data: m.members }),
  useCollectionRules: () => ({ data: m.rules }),
  useEvaluateCollectionRules: () => ({ mutate: vi.fn(), isPending: false }),
  useRemoveItemFromCollection: () => ({ mutate: m.removeAsset, isPending: false }),
  // The collection screen warms the share picker directory on open.
  usePrefetchShareablePrincipals: () => vi.fn(),
  useToggleCollectionFavorite: () => ({ mutate: vi.fn(), isPending: false }),
}));

vi.mock('@/features/dashboard/hooks/useFavoriteEnrichment', () => ({
  useAssetDisplayEnrichment: () => m.enrich,
}));

vi.mock('../components', () => ({
  CollectionFormDialog: () => null,
  CollectionRulesDialog: () => null,
  DeleteCollectionDialog: () => null,
  MoveCollectionDialog: () => null,
  ShareCollectionDialog: () => null,
}));

import { CollectionDetailRoute } from '../CollectionDetailRoute';

const base = {
  collectionId: 'c-1',
  name: 'Campaign',
  description: 'the description',
  assetCount: 2,
  subCollectionCount: 0,
  isShared: false,
  isFavorite: false,
  membershipType: 'manual' as const,
  permissions: { canEdit: true, canDelete: true, canShare: true },
};

beforeEach(() => {
  m.collection = { ...base };
  m.assets = [];
  m.children = [];
  m.ancestors = [];
  m.members = [];
  m.rules = [];
  m.enrich = { byItemId: new Map(), unavailableIds: new Set(), isEnriching: false };
  m.navigate.mockReset();
  m.removeAsset.mockReset();
});

const view = () => render(<CollectionDetailRoute collectionId="c-1" />);

describe('CollectionDetailRoute', () => {
  it('shows the name, description and membership type', () => {
    view();
    // The name also appears in the breadcrumb, so target the heading.
    expect(screen.getByRole('heading', { name: 'Campaign' })).toBeInTheDocument();
    expect(screen.getByText('the description')).toBeInTheDocument();
    expect(screen.getByTestId('membership-badge')).toBeInTheDocument();
  });

  it('renders the collection contents', () => {
    m.assets = [
      {
        ref: { kind: 'asset', assetId: 'a-1' },
        refKey: 'ASSET#a-1',
        addedAt: '2026-01-01T00:00:00Z',
        addedBy: 'u',
        position: 1024,
      },
      {
        ref: { kind: 'asset', assetId: 'a-2' },
        refKey: 'ASSET#a-2',
        addedAt: '2026-01-02T00:00:00Z',
        addedBy: 'u',
        position: 1024,
      },
    ];
    m.enrich = {
      byItemId: new Map([['a-1', { displayName: 'First asset', thumbnailUrl: 'https://x/1' }]]),
      unavailableIds: new Set(),
      isEnriching: false,
    };
    view();
    expect(screen.getAllByTestId('asset-tile')).toHaveLength(2);
    expect(screen.getByText('First asset')).toBeInTheDocument();
    // Unenriched but present: fall back to the id rather than showing nothing.
    expect(screen.getByText('a-2')).toBeInTheDocument();
  });

  it('labels an asset that can no longer be resolved', () => {
    m.assets = [
      {
        ref: { kind: 'asset', assetId: 'gone' },
        refKey: 'ASSET#gone',
        addedAt: '2026-01-01T00:00:00Z',
        addedBy: 'u',
        position: 1024,
      },
    ];
    m.enrich = { byItemId: new Map(), unavailableIds: new Set(['gone']), isEnriching: false };
    view();
    expect(screen.getByText(/no longer available/i)).toBeInTheDocument();
  });

  it('offers an empty state that fits a manual collection', () => {
    view();
    expect(screen.getByText(/Add assets from the Assets page/i)).toBeInTheDocument();
  });

  it('offers a different empty state for a smart collection', () => {
    m.collection = { ...base, membershipType: 'dynamic', assetCount: 0 };
    view();
    expect(screen.getByText(/Check the rules/i)).toBeInTheDocument();
  });

  it('shows the rules section only for dynamic or hybrid collections', () => {
    view();
    expect(screen.queryByTestId('detail-rules')).not.toBeInTheDocument();

    m.collection = { ...base, membershipType: 'hybrid' };
    view();
    expect(screen.getAllByTestId('detail-rules').length).toBeGreaterThan(0);
  });

  it('hides write actions when the API says the caller cannot write', () => {
    m.collection = {
      ...base,
      permissions: { canEdit: false, canDelete: false, canShare: false },
    };
    view();
    expect(screen.queryByTestId('detail-edit')).not.toBeInTheDocument();
    expect(screen.queryByTestId('detail-share')).not.toBeInTheDocument();
    expect(screen.queryByTestId('detail-delete')).not.toBeInTheDocument();
    expect(screen.queryByTestId('remove-asset')).not.toBeInTheDocument();
  });

  it('lists sub-collections and navigates into one', async () => {
    const { default: userEvent } = await import('@testing-library/user-event');
    m.children = [{ collectionId: 'child-1', name: 'Child one', assetCount: 3 }];
    view();
    const card = screen.getByTestId('subcollection-card');
    expect(card).toHaveTextContent('Child one');
    await userEvent.setup().click(card);
    expect(m.navigate).toHaveBeenCalledWith(
      expect.objectContaining({ params: { collectionId: 'child-1' } })
    );
  });

  it('removes an asset through the membership endpoint', async () => {
    const { default: userEvent } = await import('@testing-library/user-event');
    m.assets = [
      {
        ref: { kind: 'asset', assetId: 'a-1' },
        refKey: 'ASSET#a-1',
        addedAt: '2026-01-01T00:00:00Z',
        addedBy: 'u',
        position: 1024,
      },
    ];
    view();
    await userEvent.setup().click(screen.getByTestId('remove-asset'));
    expect(m.removeAsset).toHaveBeenCalledWith(
      expect.objectContaining({ collectionId: 'c-1', refKey: 'ASSET#a-1' }),
      expect.anything()
    );
  });

  it('disables only the row whose removal is in flight', () => {
    // Never settle, so the first removal stays pending.
    m.removeAsset.mockImplementation(() => undefined);
    const member = (id: string) => ({
      ref: { kind: 'asset', assetId: id },
      refKey: `ASSET#${id}`,
      addedAt: '2026-01-01T00:00:00Z',
      addedBy: 'u',
      position: 1024,
    });
    m.assets = [member('a-1'), member('a-2')];
    view();
    const [first, second] = screen.getAllByTestId('remove-asset');
    fireEvent.click(first!);
    expect(first).toBeDisabled();
    expect(second).not.toBeDisabled();
    fireEvent.click(second!);
    expect(m.removeAsset).toHaveBeenCalledTimes(2);
    expect(second).toBeDisabled();
    // Settling one removal re-enables only that row.
    const [, firstOpts] = m.removeAsset.mock.calls[0] as [unknown, { onSettled?: () => void }];
    act(() => firstOpts.onSettled?.());
    expect(first).not.toBeDisabled();
    expect(second).toBeDisabled();
  });

  it('warns that removing a rule-added asset is sticky', () => {
    m.collection = { ...base, membershipType: 'dynamic' };
    m.assets = [
      {
        ref: { kind: 'asset', assetId: 'a-1' },
        refKey: 'ASSET#a-1',
        addedAt: '2026-01-01T00:00:00Z',
        addedBy: 'u',
        position: 1024,
      },
    ];
    view();
    expect(screen.getByText(/will not add it back/i)).toBeInTheDocument();
  });

  it('explains a missing collection instead of rendering an empty shell', () => {
    m.collection = null;
    view();
    expect(screen.getByText(/could not be found/i)).toBeInTheDocument();
  });

  it('renders a segment item timecoded, named by kind and extent, and removes it by key', async () => {
    m.assets = [
      {
        ref: {
          kind: 'asset_segment',
          assetId: 'a-1',
          extent: {
            kind: 'time_range',
            timeRange: {
              start_time: { value: 80_040, rate: 1000 },
              duration: { value: 25_080, rate: 1000 },
            },
          },
        },
        refKey: 'ASEG#a-1#T#0000000080040000#0000000105120000',
        provenance: [{ namespace: 'audio.speaker-turns', version: 3, rowId: 'r-1' }],
        addedAt: '2026-01-01T00:00:00Z',
        addedBy: 'u',
        position: 1024,
      },
    ];
    view();
    const tile = await screen.findByTestId('asset-tile');
    expect(screen.getByTestId('segment-extent').textContent).toBe('00:01:20.040 → 00:01:45.120');
    expect(tile.getAttribute('aria-label')).toBe('Segment, 00:01:20.040 → 00:01:45.120, of a-1');
    expect(tile.textContent).toContain('from audio.speaker-turns');
    fireEvent.click(screen.getByTestId('remove-asset'));
    expect(m.removeAsset).toHaveBeenCalledWith(
      expect.objectContaining({
        collectionId: 'c-1',
        refKey: 'ASEG#a-1#T#0000000080040000#0000000105120000',
      }),
      expect.anything()
    );
  });
});
