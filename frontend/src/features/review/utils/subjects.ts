/**
 * Review subjects — pure helpers, no React.
 *
 * A review subject is an asset segment named by a platform ref; its identity is the
 * canonical `refKey`. The API stores one decision row per DECIDED subject, so the
 * review's `subjectStates` omits undecided subjects — `subjectStatesOf` restores the
 * full map every UI reads. Annotation positions are the shared `Extent`; the
 * constructors and readers here keep the viewers' millisecond / box / page vocabulary
 * at the edge.
 */

import { refKey, type Extent } from '@/shared/types/ref';
import { extentWindowMs } from '@/features/asset-bin/utils/toBinItem';
import type { RegionBox, Review, ReviewSubject, SubjectDecisionState } from '../types/review';

/** The canonical key of a subject (its decision row and back-reference key). */
export function subjectKeyOf(subject: ReviewSubject): string {
  return refKey(subject.ref);
}

/** Every declared subject across asset entries, in order. */
export function subjectsOf(review: Pick<Review, 'assets'>): ReviewSubject[] {
  return (review.assets ?? []).flatMap((a) => a.subjects ?? []);
}

/** Decision state for EVERY declared subject — undecided where the API has no row. */
export function subjectStatesOf(
  review: Pick<Review, 'assets' | 'subjectStates'>
): Record<string, SubjectDecisionState> {
  const states = review.subjectStates ?? {};
  const out: Record<string, SubjectDecisionState> = {};
  for (const subject of subjectsOf(review)) {
    const key = subjectKeyOf(subject);
    out[key] = states[key] ?? { decision: 'undecided' };
  }
  return out;
}

/** `[startMs, endMs]` of a time-based extent (a time point is zero-length); else null. */
export function extentWindow(extent: Extent | null | undefined): [number, number] | null {
  return extent ? extentWindowMs(extent) : null;
}

/** The region box of a region extent, if any. */
export function extentRegion(extent: Extent | null | undefined): RegionBox | null {
  return extent?.kind === 'region' ? extent.box : null;
}

/** The first page of a page-range extent, if any. */
export function extentPage(extent: Extent | null | undefined): number | null {
  return extent?.kind === 'page_range' ? extent.pageStart : null;
}

/** The moment a region extent belongs to, in ms (video regions), if any. */
export function extentFrameMs(extent: Extent | null | undefined): number | null {
  if (extent?.kind !== 'region' || !extent.frameTime) return null;
  const { value, rate } = extent.frameTime;
  return Math.round((value / rate) * 1000);
}

/** A `time_range` extent from milliseconds. */
export function timeRangeExtent(startMs: number, endMs: number): Extent {
  return {
    kind: 'time_range',
    timeRange: {
      start_time: { value: startMs, rate: 1000 },
      duration: { value: Math.max(endMs - startMs, 1), rate: 1000 },
    },
  };
}

/** A `time_point` extent from milliseconds. */
export function timePointExtent(atMs: number): Extent {
  return { kind: 'time_point', time: { value: Math.max(atMs, 0), rate: 1000 } };
}

/** A `region` extent, stamped with the frame it belongs to on video. */
export function regionExtent(box: RegionBox, frameMs?: number | null): Extent {
  return frameMs == null
    ? { kind: 'region', box }
    : { kind: 'region', box, frameTime: { value: Math.max(frameMs, 0), rate: 1000 } };
}

/** A single-page `page_range` extent. */
export function pageExtent(page: number): Extent {
  return { kind: 'page_range', pageStart: page, pageEnd: page };
}

/**
 * The extent a canonical subject key names, for display: `ASEG#…#T#start#end` (µs),
 * `#P#at`, `#G#first#last`. Region keys and anything else return null.
 */
export function parseKeyExtent(subjectKey: string): Extent | null {
  const parts = subjectKey.split('#');
  if (parts[0] !== 'ASEG' || parts.length < 4) return null;
  const [, , tag, a, b] = parts;
  if (tag === 'T' && b !== undefined) {
    const start = Number(a);
    const end = Number(b);
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return null;
    return {
      kind: 'time_range',
      timeRange: {
        start_time: { value: start, rate: 1_000_000 },
        duration: { value: end - start, rate: 1_000_000 },
      },
    };
  }
  if (tag === 'P') {
    const at = Number(a);
    return Number.isFinite(at)
      ? { kind: 'time_point', time: { value: at, rate: 1_000_000 } }
      : null;
  }
  if (tag === 'G' && b !== undefined) {
    return { kind: 'page_range', pageStart: Number(a), pageEnd: Number(b) };
  }
  return null;
}
