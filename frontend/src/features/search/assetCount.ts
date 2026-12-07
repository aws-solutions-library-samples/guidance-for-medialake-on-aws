/**
 * How many assets a result set covers — the ONE number the header and the Assets section
 * both show, so they cannot disagree.
 *
 * They did: the header printed the `asset` document bucket ("0 assets · 4 moments") while
 * the section counted asset cards, which include assets that matched only through a moment
 * (3). An asset found by its transcript is still an asset the reader is shown.
 *
 * `counts.assets` when the server sends it. Otherwise the largest per-lane distinct count —
 * a LOWER bound on the union, and exact whenever one lane supplies every asset (the common
 * case: a query that matched only moments, or only asset fields). It never overcounts,
 * which summing the lanes would for an asset that matched in two. Last, the rows on the
 * page, so a response with no aggregation at all (a provider lane) still reads non-zero.
 */
import type { SearchCounts } from './types';

export function distinctAssetCount(counts: SearchCounts | undefined, rowCount: number): number {
  if (counts?.assets !== undefined) return counts.assets;
  const lanes = Object.values(counts?.assetsByChannel ?? {});
  const bucket = counts?.byDocumentKind?.asset ?? 0;
  const best = Math.max(bucket, ...lanes, 0);
  return best > 0 ? best : rowCount;
}
