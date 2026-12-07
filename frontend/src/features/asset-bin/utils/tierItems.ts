/**
 * What a bulk "Move to tier…" of bin items sends: whole assets only. Storage placement
 * moves files, and a segment or an entity has no file of its own, so those are counted
 * for the panel to name instead of being dropped silently.
 */

import type { BinItem } from '../types';

export interface BinTierPlan {
  /** Distinct asset ids, in bin order. */
  assetIds: string[];
  /** Asset names by id, for the preview rows. */
  names: Record<string, string>;
  /** Bin items the move leaves out (segments, entities). */
  skippedCount: number;
}

export function binTierPlan(binItems: BinItem[]): BinTierPlan {
  const assetIds: string[] = [];
  const names: Record<string, string> = {};
  let skippedCount = 0;
  for (const { ref, display } of binItems) {
    if (ref.kind !== 'asset') {
      skippedCount += 1;
      continue;
    }
    if (ref.assetId in names) continue;
    assetIds.push(ref.assetId);
    names[ref.assetId] = display.name;
  }
  return { assetIds, names, skippedCount };
}
