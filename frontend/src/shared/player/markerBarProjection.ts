/**
 * Segment rows → Omakase marker construction args. Pure; no React, and the `import type`
 * is erased at runtime while still checking against the installed definitions.
 *
 * Three library facts drive it:
 *
 * 1. A marker has no caller-supplied id — `TimedItem`'s constructor assigns a uuid. The
 *    segment id rides in `data`, and the click payload is the full `MarkerState`, so a
 *    click resolves back to its segment without an id map.
 * 2. Temporal times are numeric STRINGS in seconds, parsed with `Number()`. Segment rows
 *    carry integer milliseconds, so the conversion happens here.
 * 3. `TimedItemTemporalUtil.validate` THROWS on `start > end`, which would abort the whole
 *    batch. Ordering is guaranteed here rather than assumed.
 */

import { TEMPORAL_MOMENT, TEMPORAL_SPAN } from './omakaseTemporal';
import type { MarkerArgs } from '@byomakase/omakase-player';
import type { SegmentItem } from '@/features/asset-detail/api/segments';

/** What a projected marker carries in `data`, for the click round-trip. */
export interface MarkerPayloadData {
  /** The segment row this marker was projected from. */
  segmentId: string;
  /** The bar it belongs to — lets one handler serve every bar. */
  barId: string;
  /** Start in milliseconds, so a seek needs no re-parse of the temporal string. */
  startMs: number;
  /**
   * A per-marker colour override, when the lane colours by entity.
   *
   * Carried on `data` rather than as a parallel array so the colour cannot desync
   * from its marker: the registry has to match the library's minted marker ids back
   * to these rows anyway, and `segmentId` is the key it matches on. Absent means
   * "paint the lane colour", which is every marker on a lane with no `colorBy`.
   */
  entityColor?: string;
  /**
   * The entity a click on this marker opens instead of selecting its row: a story band
   * (decision S9) opens its story's page. Absent for every other marker.
   */
  linkEntityId?: string;
}

export interface MarkerProjectionOptions {
  /** The bar these markers belong to; stamped into each marker's `data`. */
  barId: string;
  /**
   * The server-resolved label for a row.
   *
   * Injected rather than read here because the label is the SERVER's
   * responsibility: the client used to dig through `payload` guessing at
   * the bound schema's own field names. Omitting it falls back to the payload's
   * `label`, which is what an older service still sends.
   */
  resolveLabel?: (item: SegmentItem) => string | undefined;
  /**
   * The per-entity colour for a row, when the lane colours by entity.
   *
   * Injected for the same reason as `resolveLabel`: resolving a palette needs the
   * active theme, which is a React concern, and this module is pure. Returning
   * `undefined` leaves the marker on the lane colour.
   */
  resolveColor?: (item: SegmentItem) => string | undefined;
  /** The entity a click on the row's marker opens (see `MarkerPayloadData.linkEntityId`). */
  resolveLink?: (item: SegmentItem) => string | undefined;
}

/** Milliseconds → the numeric seconds string the library parses. */
function toSeconds(ms: number): string {
  // Three decimals: the library's timebase is seconds and sub-millisecond
  // precision is noise, but truncating to whole seconds would collapse every cue
  // in a transcript onto second boundaries.
  return (ms / 1000).toFixed(3);
}

/**
 * Project one lane's rows into marker args, dropping only rows that cannot be
 * placed on a timeline at all.
 *
 * A row with a non-finite or negative start has no position, so it is skipped —
 * rendering it at 0 would assert something false about the media. Everything else
 * is placed:
 *
 * - `endMs === startMs` (or missing/reversed) → a MOMENT. A reversed range means
 *   the producer's end is not trustworthy; collapsing to the start keeps the row
 *   visible at the one time we DO know, and avoids the validator throw that
 *   would otherwise take out the whole batch.
 * - otherwise → a SPAN.
 *
 * Moment-vs-span is decided by the DATA, not by a duration threshold. How a very
 * short span is DRAWN is `MarkerOnChromingStyle.momentToSpanningThreshold`, a
 * per-track rendering concern — encoding it per marker would bake one zoom
 * level's appearance into the data.
 */
export function projectSegmentsToMarkers(
  items: readonly SegmentItem[],
  options: MarkerProjectionOptions
): MarkerArgs[] {
  const { barId, resolveLabel, resolveColor, resolveLink } = options;
  const out: MarkerArgs[] = [];

  for (const item of items) {
    const startMs = item.startMs;
    if (!Number.isFinite(startMs) || startMs < 0) continue;

    const rawEnd = item.endMs;
    // `<= startMs` covers reversed ranges as well as zero-length ones.
    const isMoment = !Number.isFinite(rawEnd) || rawEnd <= startMs;

    const label = resolveLabel?.(item) ?? payloadLabel(item);
    const entityColor = resolveColor?.(item);
    const data: MarkerPayloadData = { segmentId: item.id, barId, startMs };
    if (entityColor) data.entityColor = entityColor;
    const linkEntityId = resolveLink?.(item);
    if (linkEntityId) data.linkEntityId = linkEntityId;

    out.push({
      temporal: isMoment
        ? { type: TEMPORAL_MOMENT, time: toSeconds(startMs) }
        : {
            type: TEMPORAL_SPAN,
            start: toSeconds(startMs),
            end: toSeconds(rawEnd),
          },
      data,
      label,
    });
  }

  return out;
}

/**
 * The payload's own `label`, when it has a usable one.
 *
 * Deliberately NOT the old `itemPrimaryText` behaviour of falling back to "the
 * first string field in the payload". That guessed at the bound schema's field
 * order and could surface an internal id or a language code as a marker's name.
 * A row with no label gets none, and the bar's own label carries the meaning.
 */
function payloadLabel(item: SegmentItem): string | undefined {
  const label = item.payload?.label;
  return typeof label === 'string' && label.trim() ? label : undefined;
}

/** Read a marker's projected payload back off a click/hover event item. */
export function readMarkerPayload(data: unknown): MarkerPayloadData | null {
  if (!data || typeof data !== 'object') return null;
  const candidate = data as Partial<MarkerPayloadData>;
  if (typeof candidate.segmentId !== 'string' || typeof candidate.barId !== 'string') return null;
  return {
    segmentId: candidate.segmentId,
    barId: candidate.barId,
    startMs: typeof candidate.startMs === 'number' ? candidate.startMs : 0,
    ...(typeof candidate.linkEntityId === 'string' && candidate.linkEntityId
      ? { linkEntityId: candidate.linkEntityId }
      : {}),
  };
}
