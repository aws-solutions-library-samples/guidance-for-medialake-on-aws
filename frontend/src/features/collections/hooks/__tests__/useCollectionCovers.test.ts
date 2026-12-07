/**
 * Cover-art resolution.
 *
 * There is barely anything left to resolve, which is the behaviour under test: a
 * collection's cover is now a stored image and the API returns the unsigned
 * `/media/display/*` path directly, so the card reads it without a second fetch.
 *
 * What is worth pinning: no asset enrichment happens any more (the old model's
 * N-per-list fan-out is gone), a collection with no cover still comes back intact,
 * and the slot is honoured so a future banner cannot leak into the poster frame.
 */

import { describe, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';

import type { Collection, CollectionCoverArt } from '../../types';

const enrichment = vi.hoisted(() => ({ mock: vi.fn() }));

// Still mocked, and still asserted on — but now to prove it is NEVER called. The
// whole point of the migration is that rendering a card costs no asset lookups.
vi.mock('@/features/dashboard/hooks/useFavoriteEnrichment', () => ({
  useAssetDisplayEnrichment: (ids: string[]) => {
    enrichment.mock(ids);
    return {
      byItemId: new Map(),
      unavailableIds: new Set<string>(),
      notFoundIds: new Set<string>(),
      isEnriching: false,
    };
  },
}));

import { useCollectionCover, useCollectionCovers } from '../useCollectionCovers';

function art(overrides: Partial<CollectionCoverArt> = {}): CollectionCoverArt {
  return {
    mediaPath: '/media/display/tenant/t1/collection/c-1/poster/abc123.webp',
    objectKey: 'tenant/t1/collection/c-1/poster/abc123.webp',
    contentType: 'image/webp',
    width: 1365,
    height: 2048,
    aspect: '2:3',
    origin: 'human',
    ...overrides,
  };
}

function collection(overrides: Partial<Collection> = {}): Collection {
  return {
    collectionId: 'c-1',
    name: 'Q4 Campaign',
    assetCount: 3,
    subCollectionCount: 0,
    isShared: false,
    isFavorite: false,
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
    ...overrides,
  } as Collection;
}

describe('useCollectionCovers', () => {
  it('reads the stored media path straight onto the card', () => {
    const { result } = renderHook(() =>
      useCollectionCovers([collection({ coverArt: { poster: art() } })])
    );

    expect(result.current.collections[0].coverImage).toBe(
      '/media/display/tenant/t1/collection/c-1/poster/abc123.webp'
    );
  });

  it('exposes the full record for a surface that needs the credit', () => {
    const attributed = art({
      attribution: { creatorName: 'A. Photographer', attributionRequired: true },
    });
    const { result } = renderHook(() =>
      useCollectionCovers([collection({ coverArt: { poster: attributed } })])
    );

    expect(result.current.collections[0].coverArtRecord?.attribution?.creatorName).toBe(
      'A. Photographer'
    );
  });

  it('costs no asset lookups', () => {
    // The old model resolved an asset reference per collection to get a presigned
    // thumbnail — an N-per-list fan-out on every render of every card.
    renderHook(() => useCollectionCovers([collection({ coverArt: { poster: art() } })]));
    expect(enrichment.mock).not.toHaveBeenCalled();
  });

  it('leaves coverImage undefined when the collection has no cover', () => {
    const { result } = renderHook(() => useCollectionCovers([collection()]));
    expect(result.current.collections[0].coverImage).toBeUndefined();
    expect(result.current.collections[0].name).toBe('Q4 Campaign');
  });

  it('ignores a slot that was not asked for', () => {
    // A banner must not render in the frame reserved for a poster — they are
    // different aspect ratios, so it would letterbox rather than error.
    const { result } = renderHook(() =>
      useCollectionCovers([collection({ coverArt: { banner: art({ aspect: '16:9' }) } })])
    );
    expect(result.current.collections[0].coverImage).toBeUndefined();
  });

  it('honours an explicit slot', () => {
    const banner = art({ aspect: '16:9', mediaPath: '/media/display/tenant/t1/x/banner/b.webp' });
    const { result } = renderHook(() =>
      useCollectionCovers([collection({ coverArt: { banner } })], 'banner')
    );
    expect(result.current.collections[0].coverImage).toBe(banner.mediaPath);
  });

  it('never reports resolving, because nothing is fetched', () => {
    const { result } = renderHook(() =>
      useCollectionCovers([collection({ coverArt: { poster: art() } })])
    );
    expect(result.current.isResolvingCovers).toBe(false);
  });

  it('tolerates an undefined collection list', () => {
    const { result } = renderHook(() => useCollectionCovers(undefined));
    expect(result.current.collections).toEqual([]);
  });
});

describe('useCollectionCover', () => {
  it('resolves a single collection', () => {
    const { result } = renderHook(() =>
      useCollectionCover(collection({ coverArt: { poster: art() } }))
    );
    expect(result.current.collection?.coverImage).toBe(art().mediaPath);
  });

  it('tolerates an undefined collection', () => {
    const { result } = renderHook(() => useCollectionCover(undefined));
    expect(result.current.collection).toBeUndefined();
  });
});
