/**
 * The grid's display model: one shape for an item whether it came from the items list (manual
 * order) or from a Search with the collection filter (sorted or filtered).
 */

import type { ContentSearchItem } from '@/features/search/types';
import type { Ref } from '@/shared/types/ref';
import type { CollectionItemListEntry, HydratedItem, ItemKind } from '../types';
import { itemRefOf } from './itemRef';

export interface GridItem {
  /** The grid's id and React key: the canonical ref key. */
  id: string;
  refKey: string;
  kind: ItemKind;
  /** The owning asset or entity. */
  refId: string;
  ref: Ref | null;
  /** Present for list items; a search hit already carries what it shows. */
  hydrated?: HydratedItem;
  /** Added by a rule and not by hand. */
  fromRule: boolean;
  source: 'list' | 'search';
}

/** The hydrated facts a card shows, whichever kind the item is. */
export interface ItemDisplay {
  name: string;
  imageUrl?: string;
  /** `found` is the only state with content to open. */
  state: HydratedItem['state'] | 'pending';
  durationSeconds?: number;
  kindLabelKey: 'ASSET' | 'SEGMENT' | 'ENTITY';
}

export function toGridItem(entry: CollectionItemListEntry): GridItem {
  const inclusions = Object.keys(entry.inclusions ?? {});
  return {
    id: entry.refKey,
    refKey: entry.refKey,
    kind: entry.kind,
    refId: entry.refId,
    ref: itemRefOf(entry),
    fromRule: inclusions.length > 0 && !inclusions.includes('manual'),
    source: 'list',
  };
}

/** A search hit as a grid item (an asset, or a moment of one). */
export function searchHitToGridItem(hit: ContentSearchItem): GridItem {
  const found: HydratedItem =
    hit.documentKind === 'asset'
      ? {
          state: 'found',
          summary: {
            kind: 'asset',
            id: hit.assetId,
            title: hit.title ?? hit.assetId,
            assetType: hit.assetType ?? null,
            status: hit.status ?? null,
            thumbnailPath: hit.thumbnailPath,
          },
        }
      : { state: 'found' };
  const key = hit.documentKind === 'asset' ? `ASSET#${hit.assetId}` : (hit.docId ?? hit.assetId);
  return {
    id: key,
    refKey: key,
    kind: hit.documentKind === 'asset' ? 'asset' : 'asset_segment',
    refId: hit.assetId,
    ref: hit.documentKind === 'asset' ? { kind: 'asset', assetId: hit.assetId } : null,
    hydrated: found,
    fromRule: false,
    source: 'search',
  };
}

export function displayOf(item: GridItem, hydrated: HydratedItem | undefined): ItemDisplay {
  const kindLabelKey =
    item.kind === 'entity' ? 'ENTITY' : item.kind === 'asset_segment' ? 'SEGMENT' : 'ASSET';
  if (!hydrated) return { name: item.refId, state: 'pending', kindLabelKey };
  const summary = hydrated.summary;
  if (!summary) return { name: item.refId, state: hydrated.state, kindLabelKey };
  if (summary.kind === 'asset') {
    return {
      name: summary.title || item.refId,
      imageUrl: summary.thumbnailPath,
      state: hydrated.state,
      durationSeconds: summary.durationSeconds,
      kindLabelKey,
    };
  }
  return {
    name: summary.name ?? item.refId,
    imageUrl: summary.thumbnail,
    state: hydrated.state,
    kindLabelKey,
  };
}
