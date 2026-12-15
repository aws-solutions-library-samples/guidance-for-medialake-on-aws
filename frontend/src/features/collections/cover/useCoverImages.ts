/**
 * `useCoverImages`: the image URL of several cover slots, whatever their source.
 *
 * - `upload`: the short-lived URL the API answers after a read check, used as the image source.
 * - `asset`: the asset's thumbnail, resolved with the hydration hooks.
 * - `auto`: the thumbnail of the first referenced item, resolved the same way.
 *
 * One call serves a whole page of cards or the three slots of a header: hydration is batched
 * and uploads are shared through the cover image cache.
 */

import { useMemo } from 'react';
import { useHydratedItems } from '../api';
import type { CollectionSummary, CoverSlot, CoverSlotView, HydrationInput } from '../types';
import { hydrationInputOf } from './hydrationInput';
import { useCoverImageUrls, type CoverImageRequest } from './useCoverImageUrl';

export interface CoverImageEntry {
  /** Names the image in the result. */
  id: string;
  view: CoverSlotView;
}

/** What hydration must resolve to show a slot; null for an upload or an empty auto slot. */
export function coverHydrationInput(view: CoverSlotView): HydrationInput | null {
  if (view.source === 'asset') {
    return { refKey: `ASSET#${view.assetId}`, kind: 'asset', refId: view.assetId };
  }
  if (view.source === 'auto') {
    const first = view.refs[0]?.refKey;
    return first ? hydrationInputOf(first) : null;
  }
  return null;
}

export function useCoverImages(entries: readonly CoverImageEntry[]): Record<string, string> {
  const inputs = useMemo(
    () =>
      entries.flatMap((entry) => {
        const input = coverHydrationInput(entry.view);
        return input ? [input] : [];
      }),
    [entries]
  );
  const { map } = useHydratedItems(inputs);

  const uploads = useMemo<CoverImageRequest[]>(
    () =>
      entries.flatMap((entry) =>
        entry.view.source === 'upload'
          ? [{ id: entry.id, path: entry.view.imagePath, version: entry.view.setAt }]
          : []
      ),
    [entries]
  );
  const uploadUrls = useCoverImageUrls(uploads);

  const out: Record<string, string> = { ...uploadUrls };
  for (const entry of entries) {
    const input = coverHydrationInput(entry.view);
    const found = input ? map[input.refKey] : undefined;
    const summary = found?.state === 'found' ? found.summary : undefined;
    const image = summary?.kind === 'asset' ? summary.thumbnailPath : summary?.thumbnail;
    if (image) out[entry.id] = image;
  }
  return out;
}

/** The cover image of each collection for one slot (default the poster), keyed by collection id. */
export function useCollectionCoverImages(
  collections: readonly Pick<CollectionSummary, 'id' | 'cover'>[],
  slot: CoverSlot = 'poster'
): Record<string, string> {
  const entries = useMemo(
    () => collections.map((c) => ({ id: c.id, view: c.cover[slot] })),
    [collections, slot]
  );
  return useCoverImages(entries);
}
