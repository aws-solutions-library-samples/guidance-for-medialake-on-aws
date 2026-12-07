/**
 * The one marker bar that does not come from a server lane: the moment a search matched.
 *
 * Built here and appended to the specs handed to `MarkerBarRegistry.sync` AFTER selection,
 * which makes it budget- and filter-exempt by construction rather than by a special case
 * inside the selector. It is not shaped as a server `MarkerBar` because there is no honest
 * value for `namespace`, `alias`, `version` or `visibilityKey` — and `visibilityKey` would
 * put the search highlight under a lane toggle, so hiding an unrelated lane could hide the
 * thing the user navigated to see. `order` is the server's to assign; this has to be first.
 *
 * `sync` prunes anything not in the specs it is given, so the bar disappears when the span
 * does. That is the whole teardown.
 */

import type { MarkerArgs } from '@byomakase/omakase-player';
import { TEMPORAL_MOMENT, TEMPORAL_SPAN } from './omakaseTemporal';
import { resolveMarkerColor } from '@/config/marker-colors';
import type { MarkerTokenPalette } from '@/config/marker-tokens';
import type { MarkerBarSpec } from './MarkerBarRegistry';

/**
 * Registry id for the linked-range bar (a search match, or an interview's span).
 *
 * A fixed, non-server-shaped id. Server bar ids are opaque and derived from
 * namespace/alias/level, so a literal cannot collide with one; and being fixed means a
 * second navigation REPLACES the bar rather than stacking another beside it.
 */
export const LINKED_RANGE_BAR_ID = 'client:linked-range';
/** The former name, kept for existing callers. */
export const SEARCH_MATCH_BAR_ID = LINKED_RANGE_BAR_ID;

/** One played part of a linked range, in seconds. */
export interface LinkedRangePart {
  startSeconds: number;
  endSeconds: number;
}

/** The span a search result said matched (or an interview's span), in seconds. */
export interface SearchMatchSpan {
  /** Where the player opens — the best-scoring instant inside the span. */
  startSeconds: number;
  /** The end of the whole matched passage. */
  endSeconds: number;
  /**
   * The parts of a joined interview (ad breaks are the gaps between them). Present only
   * when the link carried `?parts=`, which is also what marks the span as an interview.
   */
  parts?: LinkedRangePart[];
  /**
   * `interview` when the link carried parts, `story` for a story's range; absent for a
   * search match.
   */
  kind?: 'search' | 'interview' | 'story';
  /**
   * Where the range begins when the player opens later than that (`?ts=`): an interview
   * link opens at the guest's first turn while the bar still covers the lead-in. Absent
   * when the range begins at `startSeconds`.
   */
  rangeStartSeconds?: number;
  /** The guest's first turn (`?gj=`), drawn as a "guest joins" moment on the bar. */
  guestJoinsSeconds?: number;
}

/** What {@link searchMatchSpan} reads beside the start, end and parts. */
export interface SearchMatchSpanOptions {
  /** The range's own start (`?ts=`); used only when `<= start` and `< end`. */
  rangeStartSeconds?: number | null;
  /** The guest joins moment (`?gj=`); used only when inside `[rangeStart, end)`. */
  guestJoinsSeconds?: number | null;
  /** The range's kind; defaults to `interview` with parts, a search match without. */
  kind?: SearchMatchSpan['kind'];
}

function finiteNonNegative(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0;
}

/** At most this many parts are read from a link. */
export const MAX_RANGE_PARTS = 16;

function validParts(
  parts: readonly LinkedRangePart[] | null | undefined,
  start: number,
  end: number
): LinkedRangePart[] {
  if (!parts) return [];
  const out: LinkedRangePart[] = [];
  for (const part of parts.slice(0, MAX_RANGE_PARTS)) {
    const s = part?.startSeconds;
    const e = part?.endSeconds;
    if (!Number.isFinite(s) || !Number.isFinite(e) || e <= s || s < 0) continue;
    // Inside (or equal to) the span, with a millisecond of slack for rounding.
    if (s < start - 0.001 || e > end + 0.001) continue;
    // Sorted and not overlapping the previous part.
    const prev = out[out.length - 1];
    if (prev && s < prev.endSeconds) continue;
    out.push({ startSeconds: s, endSeconds: e });
  }
  return out;
}

/**
 * A span from the route's `?t=`/`?te=`, or null when there is nothing to highlight.
 *
 * Validated here rather than at the call site because both consumers — the spec and the
 * marker — must agree on what counts as a usable span, and the failure mode of
 * disagreeing is a bar that mounts with no markers in it: a visibly empty lane, which
 * reads as a loading bug rather than as absent data.
 *
 * Requires `end > start` strictly. A zero-length or reversed span cannot be drawn, and a
 * span ending before the seek point would mark a region the playhead has already passed.
 */
export function searchMatchSpan(
  startSeconds: number | undefined,
  endSeconds: number | undefined,
  parts?: readonly LinkedRangePart[] | null,
  options?: SearchMatchSpanOptions
): SearchMatchSpan | null {
  if (
    typeof startSeconds !== 'number' ||
    !Number.isFinite(startSeconds) ||
    startSeconds < 0 ||
    typeof endSeconds !== 'number' ||
    !Number.isFinite(endSeconds) ||
    endSeconds <= startSeconds
  ) {
    return null;
  }
  // The range may begin before the open point (the lead-in before the guest's turn), never
  // after it: a range starting past the playhead would mark a passage the link skipped.
  const ts = options?.rangeStartSeconds;
  const rangeStart = finiteNonNegative(ts) && ts < startSeconds ? ts : startSeconds;
  const gj = options?.guestJoinsSeconds;
  const guest = finiteNonNegative(gj) && gj >= rangeStart && gj < endSeconds ? gj : undefined;
  const extras: Pick<SearchMatchSpan, 'rangeStartSeconds' | 'guestJoinsSeconds'> = {
    ...(rangeStart < startSeconds ? { rangeStartSeconds: rangeStart } : {}),
    ...(guest === undefined ? {} : { guestJoinsSeconds: guest }),
  };
  const kind = options?.kind;
  if (parts == null) {
    return { startSeconds, endSeconds, ...extras, ...(kind ? { kind } : {}) };
  }
  const kept = validParts(parts, rangeStart, endSeconds);
  return {
    startSeconds,
    endSeconds,
    parts: kept.length > 0 ? kept : [{ startSeconds: rangeStart, endSeconds }],
    kind: kind ?? 'interview',
    ...extras,
  };
}

/**
 * The `?parts=` URL form: `start-end` pairs in seconds (three decimals), comma separated,
 * e.g. `162.58-240,300-351.585`. `null` when the text holds no usable part.
 */
export function parseRangeParts(text: string | null | undefined): LinkedRangePart[] | null {
  if (typeof text !== 'string' || text.length === 0) return null;
  const parts: LinkedRangePart[] = [];
  for (const pair of text.split(',').slice(0, MAX_RANGE_PARTS)) {
    const match = /^\s*(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)\s*$/.exec(pair);
    if (!match) continue;
    const startSeconds = Number(match[1]);
    const endSeconds = Number(match[2]);
    if (!Number.isFinite(startSeconds) || !Number.isFinite(endSeconds)) continue;
    if (endSeconds <= startSeconds) continue;
    parts.push({ startSeconds, endSeconds });
  }
  parts.sort((a, b) => a.startSeconds - b.startSeconds);
  return parts.length > 0 ? parts : null;
}

/** The inverse of {@link parseRangeParts}; `undefined` when there is nothing to write. */
export function serializeRangeParts(
  parts: readonly LinkedRangePart[] | null | undefined
): string | undefined {
  if (!parts || parts.length === 0) return undefined;
  const text = parts
    .slice(0, MAX_RANGE_PARTS)
    .filter((p) => Number.isFinite(p.startSeconds) && Number.isFinite(p.endSeconds))
    .filter((p) => p.endSeconds > p.startSeconds && p.startSeconds >= 0)
    .map((p) => `${trimSeconds(p.startSeconds)}-${trimSeconds(p.endSeconds)}`)
    .join(',');
  return text.length > 0 ? text : undefined;
}

function trimSeconds(seconds: number): string {
  return String(Number(seconds.toFixed(3)));
}

/**
 * The bar spec for a matched span.
 *
 * `visible: true` unconditionally: a candidate lane arrives hidden because a reader opts
 * into unapproved content, but this bar is the reason the page was opened. Mounting it
 * hidden would be indistinguishable from not building it at all.
 */
export function searchMatchBarSpec(label: string, palette: MarkerTokenPalette): MarkerBarSpec {
  return {
    id: SEARCH_MATCH_BAR_ID,
    label,
    // `annotations` rather than a lane's own token: the highlight is an assertion made by
    // the SEARCH, not by whatever pipeline produced the media, so borrowing a content
    // lane's colour would read as "the transcript lane matched here".
    color: resolveMarkerColor({ colorToken: 'annotations' }, palette),
    visible: true,
  };
}

/**
 * The single marker for a matched span.
 *
 * A SPAN, never a MOMENT: the point is to show how far the match extends. A moment marker
 * would draw a tick at the seek point and leave the user unable to tell whether the thing
 * they searched for lasts two seconds or two minutes.
 *
 * `data.segmentId` is the bar id rather than a real segment id. The payload shape is shared
 * with lane markers, whose click handler resolves a segment to open in the metadata editor;
 * there is no such row here, and pointing at a fabricated id would open an editor on
 * nothing. A value that cannot be mistaken for a segment id is the safe filler.
 */
export function searchMatchMarker(span: SearchMatchSpan, label: string): MarkerArgs {
  return {
    temporal: {
      type: TEMPORAL_SPAN,
      // STRINGS, three decimals — the library's timebase is seconds and takes formatted
      // values, matching `markerBarProjection.toSeconds`. Passing numbers type-checks
      // nowhere and would place the marker at 0.
      start: span.startSeconds.toFixed(3),
      end: span.endSeconds.toFixed(3),
    },
    data: {
      segmentId: SEARCH_MATCH_BAR_ID,
      barId: SEARCH_MATCH_BAR_ID,
      startMs: Math.round(span.startSeconds * 1000),
    },
    label,
  };
}

/**
 * The markers for a linked range: one span per part (a joined interview's ad breaks are
 * the gaps between them), else one for the whole span.
 *
 * `offsetSeconds` maps the span's own time (hour time for a live-source hour) into the
 * player's time: a TAMS load's time 0 is its first segment, not the hour's start. The
 * click payload keeps the unshifted start, because the seek it drives speaks hour time.
 */
export function linkedRangeMarkers(
  span: SearchMatchSpan,
  label: string,
  offsetSeconds = 0
): MarkerArgs[] {
  const parts =
    span.parts && span.parts.length > 0
      ? span.parts
      : [
          {
            startSeconds: span.rangeStartSeconds ?? span.startSeconds,
            endSeconds: span.endSeconds,
          },
        ];
  return parts.map((part) => {
    const start = Math.max(0, part.startSeconds + offsetSeconds);
    const end = Math.max(start, part.endSeconds + offsetSeconds);
    return {
      temporal: { type: TEMPORAL_SPAN, start: start.toFixed(3), end: end.toFixed(3) },
      data: {
        segmentId: LINKED_RANGE_BAR_ID,
        barId: LINKED_RANGE_BAR_ID,
        startMs: Math.round(part.startSeconds * 1000),
      },
      label,
    };
  });
}

/** The bar spec for the linked range (same treatment as the search-match bar). */
export const linkedRangeBarSpec = searchMatchBarSpec;

/** `data.kind` of the guest joins marker, so a click handler can tell it from a part. */
export const GUEST_JOINS_MARKER_KIND = 'guest-joins';

/**
 * The "guest joins" moment of an interview range, or null when the span has none.
 *
 * A MOMENT on the same bar as the range, so it reads as a point inside the interview
 * rather than as a second range. Coloured from the `people` token (the guest is a
 * person) so it stands apart from the range's `annotations` colour. The click payload
 * keeps the unshifted time, like the range markers.
 */
export function guestJoinsMarker(
  span: SearchMatchSpan,
  label: string,
  palette: MarkerTokenPalette,
  offsetSeconds = 0
): MarkerArgs | null {
  const guest = span.guestJoinsSeconds;
  if (typeof guest !== 'number' || !Number.isFinite(guest)) return null;
  const time = Math.max(0, guest + offsetSeconds);
  return {
    temporal: { type: TEMPORAL_MOMENT, time: time.toFixed(3) },
    data: {
      // Its own id: the registry paints per-marker colours by `segmentId`, and the range
      // markers share the bar id, so sharing it would paint the whole range this colour.
      segmentId: `${LINKED_RANGE_BAR_ID}:${GUEST_JOINS_MARKER_KIND}`,
      barId: LINKED_RANGE_BAR_ID,
      startMs: Math.round(guest * 1000),
      kind: GUEST_JOINS_MARKER_KIND,
      entityColor: resolveMarkerColor({ colorToken: 'people' }, palette),
    },
    label,
  };
}
