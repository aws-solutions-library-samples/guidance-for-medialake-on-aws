/**
 * "Removed by you" with Restore, and the header's permission source, counts time and covers.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';
import type { CollectionItemListEntry, HydratedItem } from '../../types';

const h = vi.hoisted(() => ({
  excluded: vi.fn(),
  hydrated: {} as Record<string, HydratedItem>,
  restoreMutate: vi.fn(),
  type: { data: { name: 'Campaign' } as { name: string } | undefined },
  typeCall: vi.fn(),
  coverGet: vi.fn(),
}));

vi.mock('@/shared/api', () => ({ api: { get: h.coverGet } }));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, ...rest }: { children: ReactNode }) => <a {...(rest as object)}>{children}</a>,
}));

vi.mock('../../api', () => ({
  useExcludedItems: h.excluded,
  useHydratedItems: () => ({ map: h.hydrated, isLoading: false }),
  useRestoreItem: () => ({ mutate: h.restoreMutate, isPending: false }),
  useCollectionType: (id: string, options?: unknown) => {
    h.typeCall(id, options);
    return h.type;
  },
}));

import { makeCollection } from '../../__tests__/fixtures';
import { CollectionHeader, coverInput } from '../CollectionHeader';
import { ExcludedItemsPanel } from '../ExcludedItemsPanel';

const entry = (refKey: string, refId: string) =>
  ({
    collectionId: 'c1',
    kind: 'asset',
    refKey,
    refId,
    orderKey: 'a',
    inclusions: { 'rule:r1': {} },
    excluded: true,
    itemVersion: 2,
  }) as CollectionItemListEntry;

const page = (items: CollectionItemListEntry[], over: Record<string, unknown> = {}) => ({
  isLoading: false,
  isError: false,
  hasNextPage: false,
  isFetchingNextPage: false,
  fetchNextPage: vi.fn(),
  refetch: vi.fn(),
  data: { pages: [{ data: { items } }] },
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  h.hydrated = {};
  h.type.data = { name: 'Campaign' };
  h.coverGet.mockImplementation(() =>
    Promise.resolve({
      data: { url: 'https://store.example/header-cover', expiresAt: '2999-01-01T00:00:00Z' },
    })
  );
  URL.revokeObjectURL = vi.fn();
});

describe('ExcludedItemsPanel', () => {
  it('lists the removed items and restores one by its ref key', async () => {
    h.excluded.mockReturnValue(page([entry('ASSET#a1', 'a1'), entry('ASSET#a2', 'a2')]));
    h.hydrated = {
      'ASSET#a1': {
        state: 'found',
        summary: {
          kind: 'asset',
          id: 'a1',
          title: 'Dropped clip',
          assetType: 'video',
          status: null,
        },
      },
    };
    render(<ExcludedItemsPanel collectionId="c1" canRestore />);
    const rows = screen.getAllByTestId('excluded-item');
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText('Dropped clip')).toBeInTheDocument();
    await userEvent.click(within(rows[0]).getByTestId('restore-item'));
    expect(h.restoreMutate).toHaveBeenCalledWith(
      { collectionId: 'c1', refKey: 'ASSET#a1' },
      expect.anything()
    );
  });

  it('offers no Restore to someone who cannot change the items', () => {
    h.excluded.mockReturnValue(page([entry('ASSET#a1', 'a1')]));
    render(<ExcludedItemsPanel collectionId="c1" canRestore={false} />);
    expect(screen.queryByTestId('restore-item')).toBeNull();
  });

  it('does not name an item the caller cannot see', () => {
    h.excluded.mockReturnValue(page([entry('ASSET#a1', 'secret-id')]));
    h.hydrated = { 'ASSET#a1': { state: 'no_access' } };
    render(<ExcludedItemsPanel collectionId="c1" canRestore />);
    expect(screen.getByTestId('excluded-item').textContent).not.toContain('secret-id');
  });

  it('says so when nothing was removed', () => {
    h.excluded.mockReturnValue(page([]));
    render(<ExcludedItemsPanel collectionId="c1" canRestore />);
    expect(screen.getByTestId('excluded-empty')).toBeInTheDocument();
  });

  it('shows an error with Retry', async () => {
    const refetch = vi.fn();
    h.excluded.mockReturnValue(page([], { isError: true, data: undefined, refetch }));
    render(<ExcludedItemsPanel collectionId="c1" canRestore />);
    await userEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(refetch).toHaveBeenCalled();
  });
});

describe('CollectionHeader', () => {
  it('shows the type, counts with their time and the three cover slots', () => {
    render(
      <CollectionHeader
        collection={makeCollection({ name: 'Finals' })}
        ancestors={[]}
        isShared={false}
      />
    );
    expect(screen.getByTestId('collection-type')).toHaveTextContent('Campaign');
    expect(screen.getByTestId('counts-as-of')).toBeInTheDocument();
    expect(screen.getByTestId('header-counts')).toHaveTextContent('45');
    expect(within(screen.getByTestId('cover-slots')).getAllByRole('listitem')).toHaveLength(3);
  });

  it('names a 403 as expected on the type read, and shows the type id when it is refused', () => {
    h.type.data = undefined;
    render(
      <CollectionHeader
        collection={makeCollection({ name: 'Finals', typeId: 'default' })}
        ancestors={[]}
        isShared={false}
      />
    );
    expect(h.typeCall).toHaveBeenCalledWith('default', { expectedStatuses: [403] });
    expect(screen.getByTestId('collection-type')).toHaveTextContent('default');
  });

  it('names the ancestor an inherited permission comes from', () => {
    const parent = makeCollection({ id: 'parent-1', name: 'Campaign 2026' });
    render(
      <CollectionHeader
        collection={makeCollection({
          myPermission: {
            level: 'editor',
            sourceId: 'parent-1',
            inherited: true,
            canDelete: false,
          },
        })}
        ancestors={[parent]}
        isShared={false}
      />
    );
    expect(screen.getByTestId('permission-source')).toHaveTextContent('Campaign 2026');
  });

  it('shows no source for a permission the person holds directly', () => {
    render(<CollectionHeader collection={makeCollection()} ancestors={[]} isShared={false} />);
    expect(screen.queryByTestId('permission-source')).toBeNull();
  });

  it('shows the source of each cover slot', () => {
    render(
      <CollectionHeader
        collection={makeCollection({
          cover: {
            poster: { source: 'asset', assetId: 'a1' },
            banner: { source: 'upload', hasImage: true, imagePath: '/x', width: 1, height: 1 },
            square: { source: 'auto', refs: [] },
          },
        })}
        ancestors={[]}
        isShared={false}
      />
    );
    const sources = screen.getAllByTestId('cover-source').map((n) => n.textContent);
    expect(sources).toEqual(['From an asset', 'Uploaded image', 'Automatic']);
  });
});

describe('CollectionHeader covers', () => {
  it('shows an uploaded cover through a credentialed fetch and an asset cover by its thumbnail', async () => {
    h.hydrated = {
      'ASSET#a1': {
        state: 'found',
        summary: { kind: 'asset', id: 'a1', title: 'A', thumbnailPath: '/thumb/a1.jpg' },
      } as HydratedItem,
    };
    const { unmount } = render(
      <CollectionHeader
        collection={makeCollection({
          cover: {
            poster: { source: 'asset', assetId: 'a1' },
            banner: {
              source: 'upload',
              hasImage: true,
              imagePath: '/collections/c1/cover/banner/image-url',
              width: 1,
              height: 1,
            },
            square: { source: 'auto', refs: [] },
          },
        })}
        ancestors={[]}
        isShared={false}
      />
    );
    const banner = screen.getByTestId('cover-slot-banner');
    await waitFor(() =>
      expect(banner.querySelector('img')).toHaveAttribute(
        'src',
        'https://store.example/header-cover'
      )
    );
    expect(h.coverGet).toHaveBeenCalledWith(
      'collections/c1/cover/banner/image-url',
      expect.anything()
    );
    expect(screen.getByTestId('cover-slot-poster').querySelector('img')).toHaveAttribute(
      'src',
      '/thumb/a1.jpg'
    );
    unmount();
  });
});

describe('coverInput', () => {
  it('hydrates an asset slot and the first item of an automatic slot, never an upload', () => {
    expect(coverInput({ source: 'asset', assetId: 'a1' })).toEqual({
      refKey: 'ASSET#a1',
      kind: 'asset',
      refId: 'a1',
    });
    expect(coverInput({ source: 'auto', refs: [{ refKey: 'ENTITY#e1' }] })).toEqual({
      refKey: 'ENTITY#e1',
      kind: 'entity',
      refId: 'e1',
    });
    expect(coverInput({ source: 'auto', refs: [] })).toBeNull();
    expect(
      coverInput({ source: 'upload', hasImage: true, imagePath: '/x', width: null, height: null })
    ).toBeNull();
  });
});
