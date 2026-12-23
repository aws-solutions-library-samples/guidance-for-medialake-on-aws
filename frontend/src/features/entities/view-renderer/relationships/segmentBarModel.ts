/**
 * The `segment-bar`'s pure model: which rows land on the time bar, on which track, and where.
 *
 * ## What a row's range is
 *
 * The bar is a POSITION IN A PROGRAMME, not a calendar: `has-participant` links carry
 * `startTime` / `endTime` on every link, written by `materialize-entity-graph` as the
 * pipeline's own timecode STRINGS (`"00:05:34.182"`), while any other writer may send a
 * number of seconds. Both go through `edgeTimeToSeconds`, the one parser the asset page's
 * Entities panel and the interview range link already use, so the three surfaces cannot
 * disagree about what a value means. An ISO date is NOT a usable range here and lands in
 * {@link SegmentBarModel.unplaced}: the calendar reading of edge dates is the `timeline`
 * component's job.
 *
 * A usable range is a start AND an end, with the end strictly after the start. Anything else
 * (a missing end, an unparseable value, a zero-length range) is listed under the bar rather
 * than dropped, so a link never silently disappears from a section that exists to show them.
 *
 * ## Scale
 *
 * From the earliest start to the latest end among the rows that LOADED and have a usable
 * range. Positions are percentages applied as inline styles (Tailwind has no safelist, and a
 * value in jsdom is assertable where a class is only a string), and a segment is never
 * narrower than {@link MIN_SEGMENT_PCT} so a very short range is still a mark.
 *
 * `.ts`, not `.tsx`: pure functions, so no `react-refresh` warning budget is spent.
 */

import { edgeTimeToSeconds } from '@/shared/utils/edgeTime';
import type { RelationshipSectionRow } from '../../api';
import type { ViewSectionDefinition } from '../types';

/** The edge fields a link's range is read from when `bindings` names none. */
export const DEFAULT_START_FIELD = 'startTime';
export const DEFAULT_END_FIELD = 'endTime';

/** The narrowest a segment is drawn, in percent of the bar. */
export const MIN_SEGMENT_PCT = 1;

/** One link drawn on its counterpart's track. */
export interface Segment {
  row: RelationshipSectionRow;
  startSeconds: number;
  endSeconds: number;
  /** Left edge, percent of the bar. */
  left: number;
  /** Width, percent of the bar, never below {@link MIN_SEGMENT_PCT}. */
  width: number;
}

/** One counterpart's track: every segment of that counterpart, in row order. */
export interface Track {
  counterpartId: string;
  /** The counterpart's first row — what the label links through. */
  row: RelationshipSectionRow;
  segments: Segment[];
}

export interface SegmentBarModel {
  tracks: Track[];
  /** Rows with no usable range, in row order. Listed under the bar. */
  unplaced: RelationshipSectionRow[];
  /** The scale, in seconds; `null` when no row has a usable range. */
  min: number | null;
  max: number | null;
}

function fieldName(value: unknown, fallback: string): string {
  return typeof value === 'string' && value.trim() !== '' ? value.trim() : fallback;
}

/** The edge fields this section reads a range from. */
export function segmentFieldsOf(section: ViewSectionDefinition): { start: string; end: string } {
  return {
    start: fieldName(section.bindings?.startField, DEFAULT_START_FIELD),
    end: fieldName(section.bindings?.endField, DEFAULT_END_FIELD),
  };
}

/** One row's usable range in seconds, or `null`. */
export function segmentRangeOf(
  row: RelationshipSectionRow,
  fields: { start: string; end: string }
): { startSeconds: number; endSeconds: number } | null {
  const startSeconds = edgeTimeToSeconds(row.metadata?.[fields.start]);
  const endSeconds = edgeTimeToSeconds(row.metadata?.[fields.end]);
  if (startSeconds === null || endSeconds === null || endSeconds <= startSeconds) return null;
  return { startSeconds, endSeconds };
}

/**
 * Tracks, segments and the scale for these rows.
 *
 * Tracks keep first-appearance order, which is the server's sort order, so the profile's
 * `sort` decides the order of the tracks as it does everywhere else.
 */
export function segmentBarOf(
  rows: readonly RelationshipSectionRow[],
  section: ViewSectionDefinition
): SegmentBarModel {
  const fields = segmentFieldsOf(section);
  const placed: { row: RelationshipSectionRow; startSeconds: number; endSeconds: number }[] = [];
  const unplaced: RelationshipSectionRow[] = [];
  for (const row of rows) {
    const range = segmentRangeOf(row, fields);
    if (range === null) unplaced.push(row);
    else placed.push({ row, ...range });
  }
  if (placed.length === 0) return { tracks: [], unplaced, min: null, max: null };

  const min = Math.min(...placed.map((item) => item.startSeconds));
  const max = Math.max(...placed.map((item) => item.endSeconds));
  const span = max - min;

  const byCounterpart = new Map<string, Track>();
  for (const item of placed) {
    // A counterpart with no id cannot share a track with anything: key it by the row.
    const key = item.row.counterpart.entityId || `row:${item.row.relationshipId}`;
    const left = ((item.startSeconds - min) / span) * 100;
    const width = Math.max(((item.endSeconds - item.startSeconds) / span) * 100, MIN_SEGMENT_PCT);
    const segment: Segment = {
      row: item.row,
      startSeconds: item.startSeconds,
      endSeconds: item.endSeconds,
      left: Math.min(left, 100 - MIN_SEGMENT_PCT),
      width,
    };
    const track = byCounterpart.get(key);
    if (track) track.segments.push(segment);
    else
      byCounterpart.set(key, {
        counterpartId: item.row.counterpart.entityId,
        row: item.row,
        segments: [segment],
      });
  }
  return { tracks: [...byCounterpart.values()], unplaced, min, max };
}
