/**
 * Subject helpers for the Request Review flow.
 *
 * Maps an asset type to its single applicable extent family and validates a draft
 * subject client-side (start < end, pages ≥ 1, etc.) before the backend's
 * authoritative validation. A draft becomes an `asset_segment` ref on the reviewed
 * asset. Images use a "region note" — a labeled full-frame region (the precise
 * region editor lives in the review workspace); the note rides on the label.
 *
 * A draft may be PICKED from a lane row instead of drawn: it then carries the row as
 * provenance and the lane version it was picked at, so the reviewer decides on
 * exactly the rows the requester saw.
 */

import { getMaxReviewSubjects } from '@/config/awsConfig';
import type { Extent, Provenance } from '@/shared/types/ref';
import type { ReviewSubjectInput } from '../../types/review';
import { pageExtent, timeRangeExtent } from '../../utils/subjects';

/** Which anchor family applies to a given asset type. */
export type SegmentMode = 'time' | 'page' | 'region' | 'unsupported';

const TIME_TYPES = new Set(['video', 'audio']);
const PAGE_TYPES = new Set(['document', 'pdf']);
const REGION_TYPES = new Set(['image']);

/** Resolve the segment editing mode for an asset type. */
export function segmentModeForAssetType(assetType: string | null | undefined): SegmentMode {
  if (!assetType) return 'unsupported';
  if (TIME_TYPES.has(assetType)) return 'time';
  if (PAGE_TYPES.has(assetType)) return 'page';
  if (REGION_TYPES.has(assetType)) return 'region';
  return 'unsupported';
}

/**
 * Max subjects the request UI offers: the deploy-config `max_review_subjects`
 * read from the runtime config. The API enforces the same value.
 */
export function maxSubjectsPerReview(): number {
  return getMaxReviewSubjects();
}

/**
 * A draft segment as edited in the UI — string-typed numeric inputs so partial
 * entry doesn't coerce to NaN mid-typing. Converted to a wire `ReviewSegmentInput`
 * only after passing validation.
 */
export interface DraftSegment {
  segmentId: string;
  label: string;
  mode: SegmentMode;
  /** TIME_RANGE (ms). */
  timeStartMs: string;
  timeEndMs: string;
  /** PAGE_RANGE. */
  pageStart: string;
  pageEnd: string;
  /** Set when the draft was picked from a lane row. */
  provenance?: Provenance;
}

/** Create an empty draft segment for a mode. */
export function newDraftSegment(mode: SegmentMode): DraftSegment {
  return {
    segmentId: `seg_${crypto.randomUUID()}`,
    label: '',
    mode,
    timeStartMs: '',
    timeEndMs: '',
    pageStart: '',
    pageEnd: '',
  };
}

/**
 * Validate a draft segment, returning an i18n key for the first error or `null`
 * when valid. Keys are under `review:REQUEST.SEGMENTS.ERRORS.*`.
 */
export function validateDraftSegment(draft: DraftSegment): string | null {
  if (draft.mode === 'time') {
    const start = Number(draft.timeStartMs);
    const end = Number(draft.timeEndMs);
    if (draft.timeStartMs === '' || draft.timeEndMs === '') return 'TIME_REQUIRED';
    if (Number.isNaN(start) || Number.isNaN(end)) return 'TIME_INVALID';
    if (start < 0) return 'TIME_NEGATIVE';
    if (start >= end) return 'TIME_ORDER';
    return null;
  }
  if (draft.mode === 'page') {
    const start = Number(draft.pageStart);
    const end = Number(draft.pageEnd);
    if (draft.pageStart === '' || draft.pageEnd === '') return 'PAGE_REQUIRED';
    if (!Number.isInteger(start) || !Number.isInteger(end)) return 'PAGE_INTEGER';
    if (start < 1) return 'PAGE_MIN';
    if (end < start) return 'PAGE_ORDER';
    return null;
  }
  if (draft.mode === 'region') {
    // Region note: the label is the note. A full-frame box is applied on convert.
    if (!draft.label.trim()) return 'REGION_NOTE_REQUIRED';
    return null;
  }
  return null;
}

/** A draft picked from one lane row (time-based lanes). */
export function draftFromLaneRow(row: {
  id: string;
  startMs: number;
  endMs: number;
  label: string;
  namespace: string;
  version: number;
}): DraftSegment {
  return {
    segmentId: `seg_${crypto.randomUUID()}`,
    label: row.label,
    mode: 'time',
    timeStartMs: String(row.startMs),
    timeEndMs: String(Math.max(row.endMs, row.startMs + 1)),
    pageStart: '',
    pageEnd: '',
    provenance: { namespace: row.namespace, version: row.version, rowId: row.id },
  };
}

const EXTENT_FIELDS = ['timeStartMs', 'timeEndMs', 'pageStart', 'pageEnd'] as const;

/**
 * Apply an edit to a draft. Editing a picked draft's range makes it a drawn one: its
 * provenance and pinned lane version named the row the requester picked, and would
 * claim a moment the subject no longer covers. A label edit keeps the provenance.
 */
export function applyDraftPatch(draft: DraftSegment, patch: Partial<DraftSegment>): DraftSegment {
  const next = { ...draft, ...patch };
  const moved = EXTENT_FIELDS.some((f) => f in patch && patch[f] !== draft[f]);
  if (moved && next.provenance) delete next.provenance;
  return next;
}

function draftExtent(draft: DraftSegment): Extent {
  if (draft.mode === 'time') {
    return timeRangeExtent(Number(draft.timeStartMs), Number(draft.timeEndMs));
  }
  if (draft.mode === 'page') {
    return {
      kind: 'page_range',
      pageStart: Number(draft.pageStart),
      pageEnd: Number(draft.pageEnd),
    };
  }
  if (draft.mode === 'region') {
    // Full-frame region — the precise box is drawn in the workspace.
    return { kind: 'region', box: { x: 0, y: 0, width: 1, height: 1 } };
  }
  return pageExtent(1);
}

/**
 * Convert validated drafts to wire subjects on `assetId` (assumes they passed
 * validation). Drafts that land on the same extent collapse to one subject — the
 * API refuses duplicates, and two identical moments are one subject. A picked draft
 * carries its row as provenance and pins its lane version.
 */
export function draftsToSubjects(assetId: string, drafts: DraftSegment[]): ReviewSubjectInput[] {
  const seen = new Set<string>();
  const out: ReviewSubjectInput[] = [];
  for (const draft of drafts) {
    const extent = draftExtent(draft);
    const identity = JSON.stringify(extent);
    if (seen.has(identity)) continue;
    seen.add(identity);
    out.push({
      ref: { kind: 'asset_segment', assetId, extent },
      label: draft.label.trim(),
      ...(draft.provenance
        ? {
            provenance: [draft.provenance],
            metadata: {
              include: 'all',
              versions: { [draft.provenance.namespace]: draft.provenance.version },
            },
          }
        : {}),
    });
  }
  return out;
}
