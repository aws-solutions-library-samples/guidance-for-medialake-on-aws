/** The rows of the card grid, from what `POST /search` returned. */
import type { AssetSearchItem } from '@/features/search/types';

/** What `POST /search` returns for a hit, asset or moment (the fields the cards read). */
export interface ResultHit {
  documentKind?: string;
  assetId?: string;
  docId?: string;
  title?: string;
  assetType?: string;
  assetTitle?: string;
  owningAsset?: Partial<AssetSearchItem>;
  [key: string]: unknown;
}

export interface ResultRow {
  id: string;
  item: AssetSearchItem;
}

/** One asset row per asset: a moment becomes its owning asset; later hits of it are dropped. */
export function toAssetRows(
  hits: readonly ResultHit[],
  canOpen: (id: string) => boolean
): ResultRow[] {
  const seen = new Set<string>();
  const rows: ResultRow[] = [];
  for (const hit of hits) {
    const assetId = hit.assetId;
    if (!assetId || seen.has(assetId) || !canOpen(assetId)) continue;
    seen.add(assetId);
    const moment = hit.documentKind === 'segment';
    const owner = moment ? (hit.owningAsset ?? {}) : {};
    const item = {
      ...(moment ? owner : hit),
      documentKind: 'asset',
      assetId,
      title: (moment ? (owner.title ?? hit.assetTitle ?? hit.title) : hit.title) || undefined,
      assetType: (moment ? (owner.assetType ?? hit.assetType) : hit.assetType) || undefined,
    } as unknown as AssetSearchItem;
    rows.push({ id: assetId, item });
  }
  return rows;
}
