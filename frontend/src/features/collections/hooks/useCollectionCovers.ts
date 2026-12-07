/**
 * Collection cover-art resolution.
 *
 * There is almost nothing to resolve any more, and that is the point.
 *
 * A collection now stores its cover as a real image in the managed Display
 * bucket, and the API returns the unsigned `/media/display/*` path directly on
 * `coverArt[slot].mediaPath`. An `<img>` can use it as-is: authorization comes
 * from the tenant media cookie the app shell already mints, and the object is
 * immutable (its key contains a content hash), so it caches for a year.
 *
 * What this replaced: `coverImageAssetId` held an ASSET reference, so every card
 * had to fetch the asset, read its presigned `thumbnailUrl`, and hope it was
 * still there. That meant an N-asset enrichment pass per collection list, a URL
 * that expired, and a cover that silently blanked when the asset left the
 * collection. The hook survives as a thin adapter so callers did not all have to
 * change shape at once, and because `isResolvingCovers` is still part of a few
 * render decisions.
 */

import { useMemo } from 'react';

import { DEFAULT_ART_SLOT, type ArtSlot } from '@/shared/imaging/art-bake';

import type { Collection, CollectionCoverArt } from '../types';

/** A collection plus its resolved cover URL, ready for a card. */
export interface CollectionWithCover extends Collection {
  /** Unsigned `/media/display/*` path for the cover, when one is set. */
  coverImage?: string;
  /** The full record, for a surface that needs the credit or the dimensions. */
  coverArtRecord?: CollectionCoverArt;
}

/**
 * Attach the cover image path for a list of collections.
 *
 * Synchronous and allocation-cheap — no queries, no fan-out. `isResolvingCovers`
 * is always `false`; it is kept so callers that gate a placeholder on it keep
 * compiling, and so the flag has one honest answer rather than being deleted from
 * a dozen call sites in the same change.
 */
export function useCollectionCovers(
  collections: Collection[] | undefined,
  slot: ArtSlot = DEFAULT_ART_SLOT
) {
  const withCovers = useMemo<CollectionWithCover[]>(
    () =>
      (collections ?? []).map((collection) => {
        const record = collection.coverArt?.[slot];
        if (!record?.mediaPath) return collection;
        return { ...collection, coverImage: record.mediaPath, coverArtRecord: record };
      }),
    [collections, slot]
  );

  return { collections: withCovers, isResolvingCovers: false };
}

/**
 * Resolve the cover for a single collection.
 *
 * Thin wrapper over {@link useCollectionCovers} so a detail view does not have to
 * build a one-element array.
 */
export function useCollectionCover(
  collection: Collection | undefined,
  slot: ArtSlot = DEFAULT_ART_SLOT
) {
  const single = useMemo(() => (collection ? [collection] : []), [collection]);
  const { collections, isResolvingCovers } = useCollectionCovers(single, slot);
  return { collection: collections[0], isResolvingCovers };
}
