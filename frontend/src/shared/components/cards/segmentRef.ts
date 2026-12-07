/**
 * The platform reference a segment card stands for.
 *
 * A `SegmentCardData` row is a MOMENT: an asset plus an interval. Its identity across the
 * platform is the `asset_segment` ref built from that interval — never the search document
 * id (a projection) and never the lane row id (provenance). Provenance travels beside it.
 */

import {
  ExtentSchema,
  parseRef,
  refKey,
  type AssetSegmentRef,
  type Provenance,
} from '@/shared/types/ref';
import type { SegmentCardData } from './types';

export interface SegmentCardRef {
  ref: AssetSegmentRef;
  refKey: string;
  provenance: Provenance[];
}

/** The ref for a card, or null when the row carries no usable interval. */
export function toAssetSegmentRef(data: SegmentCardData): SegmentCardRef | null {
  const { startMs, endMs } = data;
  if (!Number.isFinite(startMs) || (startMs as number) < 0) return null;
  const start = { value: startMs as number, rate: 1000 };
  const extent = ExtentSchema.safeParse(
    Number.isFinite(endMs) && (endMs as number) > (startMs as number)
      ? {
          kind: 'time_range',
          timeRange: {
            start_time: start,
            duration: { value: (endMs as number) - (startMs as number), rate: 1000 },
          },
        }
      : { kind: 'time_point', time: start }
  );
  if (!extent.success) return null;
  const ref = parseRef({ kind: 'asset_segment', assetId: data.assetId, extent: extent.data });
  if (ref.kind !== 'asset_segment') return null;
  // Lane provenance when the row came from one lane. A merged moment's contributors are
  // not on the card (only their count), and a semantic moment has no row at all.
  const provenance: Provenance[] =
    data.namespace && data.sourceRowId && data.sourceVersion
      ? [{ namespace: data.namespace, version: data.sourceVersion, rowId: data.sourceRowId }]
      : [];
  return { ref, refKey: refKey(ref), provenance };
}
