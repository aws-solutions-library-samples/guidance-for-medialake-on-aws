/**
 * Mappers onto the bin's BinItem shape, and from a BinItem onto a launch subject.
 *
 * A bin item is a platform reference plus a display cache; what the
 * launch routes receive is the reference (flattened) plus provenance and the owning
 * asset's type for eligibility.
 */

import type { AssetCardData, SegmentCardData, SegmentCardRef } from '@/shared/components/cards';
import {
  rationalToMicroseconds,
  timeRangeMicroseconds,
  type Extent,
  type Ref,
} from '@/shared/types/ref';
import { formatMediaPosition, type FrameRate } from '@/shared/utils/timecode';
import type { BinItem, BinItemDisplay, BinItemInput, LaunchSubject } from '../types';

/** Collapse the app's wide AssetType union onto the bin's compact one. */
export function toBinAssetType(type: string | undefined): BinItemDisplay['type'] {
  switch (type) {
    case 'image':
    case 'video':
    case 'audio':
      return type;
    case 'document':
    case 'pdf':
      return 'document';
    default:
      return 'other';
  }
}

/** Map an AssetCardData (grid/card surfaces) onto a whole-asset bin item. */
export function cardDataToBinItem(asset: AssetCardData): BinItemInput {
  return {
    ref: { kind: 'asset', assetId: asset.id },
    display: {
      name: asset.filename,
      type: toBinAssetType(asset.type),
      thumbnail: asset.thumbnail,
      size: asset.fileSize,
    },
  };
}

/** Map a segment card's ref (plus the card for display) onto an asset-segment bin item. */
export function segmentToBinItem(segment: SegmentCardRef, data: SegmentCardData): BinItemInput {
  return {
    ref: segment.ref,
    ...(segment.provenance.length > 0 ? { provenance: segment.provenance } : {}),
    display: {
      name: data.assetTitle ?? data.assetId,
      type: toBinAssetType(data.assetType),
      ...(data.namespace ? { lane: data.namespace } : {}),
    },
  };
}

/** A whole-asset item built from the pieces a non-card surface has to hand. */
export function assetToBinItem(asset: {
  id: string;
  name: string;
  type: string | undefined;
  thumbnail?: string;
  size?: string;
}): BinItemInput {
  return {
    ref: { kind: 'asset', assetId: asset.id },
    display: {
      name: asset.name,
      type: toBinAssetType(asset.type),
      thumbnail: asset.thumbnail,
      size: asset.size,
    },
  };
}

/** `[startMs, endMs]` of a time-based extent; `null` for pages and regions. */
export function extentWindowMs(extent: Extent): [number, number] | null {
  if (extent.kind === 'time_range') {
    const [start, end] = timeRangeMicroseconds(extent.timeRange);
    return [Number(start / 1000n), Number((end + 999n) / 1000n)];
  }
  if (extent.kind === 'time_point') {
    const at = Number(rationalToMicroseconds(extent.time) / 1000n);
    return [at, at];
  }
  return null;
}

/** The extent as the UI shows it beside the parent: `01:20.04 → 01:45.12`, `p. 3–4`. */
export function describeExtent(extent: Extent, rate?: FrameRate): string {
  switch (extent.kind) {
    case 'time_range': {
      const [start, end] = extentWindowMs(extent) as [number, number];
      return `${formatMediaPosition(start, rate)} → ${formatMediaPosition(end, rate)}`;
    }
    case 'time_point':
      return formatMediaPosition((extentWindowMs(extent) as [number, number])[0], rate);
    case 'page_range':
      return extent.pageStart === extent.pageEnd
        ? `p. ${extent.pageStart}`
        : `p. ${extent.pageStart}–${extent.pageEnd}`;
    case 'region': {
      const at = extent.frameTime
        ? ` @ ${formatMediaPosition(Number(rationalToMicroseconds(extent.frameTime) / 1000n), rate)}`
        : '';
      return `${Math.round(extent.box.width * 100)}×${Math.round(extent.box.height * 100)}%${at}`;
    }
  }
}

/** Duration of a time-range extent in milliseconds; `null` otherwise. */
export function extentDurationMs(extent: Extent): number | null {
  if (extent.kind !== 'time_range') return null;
  const [start, end] = extentWindowMs(extent) as [number, number];
  return end - start;
}

/** The subject the launch routes take for one bin item. */
export function toLaunchSubject(item: BinItem): LaunchSubject {
  const ref: Ref = item.ref;
  return {
    ...ref,
    ...(item.provenance && item.provenance.length > 0 ? { provenance: item.provenance } : {}),
    ...(ref.kind === 'entity'
      ? item.display.entityType
        ? { entityType: item.display.entityType }
        : {}
      : { assetType: item.display.type }),
  };
}
