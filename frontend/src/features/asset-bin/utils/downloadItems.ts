/**
 * What a Download of bin items sends: whole assets, and the segments that have a file to
 * cut out of them (server-side):
 *
 * - a time range of a video or audio asset: a clip;
 * - a point in a video: the still frame;
 * - a region of an image, or of a video frame (with its frame time): the crop;
 * - a page range of a document: those pages, as a PDF.
 *
 * Everything else (entities, a point in audio, a region of a video with no frame) is
 * counted so the panel can say so instead of dropping it silently.
 */

import type { DownloadItem } from '@/features/downloads';
import type { Extent } from '@/shared/types/ref';
import type { BinItem } from '../types';

export interface BinDownloadPlan {
  items: DownloadItem[];
  /** How many of those items are segment clips. */
  segmentCount: number;
  /** Bin items the download leaves out. */
  skippedCount: number;
}

/** Whether a segment of an asset of this display type has a file to cut out. */
export function isDownloadableSegment(extent: Extent, type: BinItem['display']['type']): boolean {
  switch (extent.kind) {
    case 'time_range':
      return type === 'video' || type === 'audio';
    case 'time_point':
      return type === 'video';
    case 'region':
      return type === 'image' || (type === 'video' && extent.frameTime !== undefined);
    case 'page_range':
      return type === 'document';
    default:
      return false;
  }
}

export function binDownloadPlan(binItems: BinItem[]): BinDownloadPlan {
  const items: DownloadItem[] = [];
  const seen = new Set<string>();
  let segmentCount = 0;
  let skippedCount = 0;
  for (const item of binItems) {
    const { ref } = item;
    if (ref.kind === 'asset') {
      const key = `asset:${ref.assetId}`;
      if (!seen.has(key)) {
        seen.add(key);
        items.push({ assetId: ref.assetId });
      }
      continue;
    }
    if (ref.kind === 'asset_segment' && isDownloadableSegment(ref.extent, item.display.type)) {
      if (!seen.has(item.refKey)) {
        seen.add(item.refKey);
        items.push({ assetId: ref.assetId, extent: ref.extent });
        segmentCount += 1;
      }
      continue;
    }
    skippedCount += 1;
  }
  return { items, segmentCount, skippedCount };
}
