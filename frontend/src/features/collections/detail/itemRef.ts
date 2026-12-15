/**
 * The reference an item points at, read from a list entry.
 *
 * The documented wire shape of a list entry carries `ref`. The items list does not return it
 * yet (it carries `refKey`, `kind` and `refId`), and a segment's extent is encoded in its
 * canonical key (`ASEG#{assetId}#T#{startUs}#{endUs}` and the point, page and region forms), so
 * the extent is read back from the key when `ref` is absent. Once the list returns `ref`, it
 * wins and the key is never parsed.
 */

import {
  extentSeekSeconds,
  refKey as canonicalRefKey,
  type Extent,
  type Ref,
} from '@/shared/types/ref';
import type { CollectionItemListEntry } from '../types';

const MICROSECONDS = 1_000_000;

const time = (us: number) => ({ value: us, rate: MICROSECONDS });

function extentFromKey(parts: string[]): Extent | null {
  const [tag, ...rest] = parts;
  const n = (v: string) => Number(v);
  switch (tag) {
    case 'T': {
      const [start, end] = rest.map(n);
      if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return null;
      return {
        kind: 'time_range',
        timeRange: { start_time: time(start), duration: time(end - start) },
      };
    }
    case 'P': {
      const [at] = rest.map(n);
      return Number.isFinite(at) ? { kind: 'time_point', time: time(at) } : null;
    }
    case 'G': {
      const [pageStart, pageEnd] = rest.map(n);
      return Number.isFinite(pageStart) && Number.isFinite(pageEnd)
        ? { kind: 'page_range', pageStart, pageEnd }
        : null;
    }
    case 'R': {
      const [x, y, width, height] = rest.slice(0, 4).map((v) => n(v) / MICROSECONDS);
      const frame = rest[4];
      if ([x, y, width, height].some((v) => !Number.isFinite(v))) return null;
      return {
        kind: 'region',
        box: { x, y, width, height },
        ...(frame && frame !== '-' ? { frameTime: time(n(frame)) } : {}),
      };
    }
    default:
      return null;
  }
}

/** Parse a canonical ref key into a ref; `null` for a key this does not recognise. */
export function refFromKey(refKey: string): Ref | null {
  const [prefix, id, ...rest] = refKey.split('#');
  if (!id) return null;
  if (prefix === 'ASSET') return { kind: 'asset', assetId: id };
  if (prefix === 'ENTITY') return { kind: 'entity', entityId: id };
  if (prefix === 'ASEG') {
    const extent = extentFromKey(rest);
    return extent ? { kind: 'asset_segment', assetId: id, extent } : null;
  }
  return null;
}

/** The ref of a list entry: the one the list returned, else the one its key encodes. */
export function itemRefOf(entry: Pick<CollectionItemListEntry, 'refKey' | 'ref'>): Ref | null {
  return entry.ref ?? refFromKey(entry.refKey);
}

/** Where a segment starts and ends, in seconds, for display and to open the player there. */
export function segmentSeconds(ref: Ref | null): { start: number; end?: number } | null {
  if (ref?.kind !== 'asset_segment') return null;
  const seek = extentSeekSeconds(ref.extent);
  return seek ? { start: seek.startSeconds, end: seek.endSeconds } : null;
}

/** `m:ss`, or `h:mm:ss` from an hour up. */
export function formatClock(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds));
  const h = Math.floor(whole / 3600);
  const m = Math.floor((whole % 3600) / 60);
  const s = whole % 60;
  const two = (v: number) => String(v).padStart(2, '0');
  return h > 0 ? `${h}:${two(m)}:${two(s)}` : `${m}:${two(s)}`;
}

/** A readable extent: a time span, a point, a page range or "region". */
export function describeExtent(ref: Ref | null): string | null {
  if (ref?.kind !== 'asset_segment') return null;
  const { extent } = ref;
  switch (extent.kind) {
    case 'time_range': {
      const seek = extentSeekSeconds(extent);
      return seek
        ? `${formatClock(seek.startSeconds)}–${formatClock(seek.endSeconds ?? seek.startSeconds)}`
        : null;
    }
    case 'time_point': {
      const seek = extentSeekSeconds(extent);
      return seek ? formatClock(seek.startSeconds) : null;
    }
    case 'page_range':
      return extent.pageStart === extent.pageEnd
        ? `p. ${extent.pageStart}`
        : `pp. ${extent.pageStart}–${extent.pageEnd}`;
    case 'region':
      return null;
  }
}

/** Whether two refs name the same item (their canonical keys match). */
export function sameRef(a: Ref, b: Ref): boolean {
  return canonicalRefKey(a) === canonicalRefKey(b);
}
