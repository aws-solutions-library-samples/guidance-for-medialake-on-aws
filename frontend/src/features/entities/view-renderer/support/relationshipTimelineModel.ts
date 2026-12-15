/**
 * The relationship-sourced TIMELINE's pure model — lanes, bars, markers and the scale
 *.
 *
 * With a `relationshipProfile` a timeline draws the relationship's EDGES over time: one
 * lane per counterpart, and in it
 *
 * - a **bar** per edge that carries both `startDate` and `endDate`;
 * - a **marker** per edge that carries one of them (an instant);
 * - a **hollow marker** per undated edge, placed at the row's `createdAt` (clamped into
 *   the scale), whose tooltip says the link has no dates — present, so the lane does not
 *   silently lose a link, and hollow, so it never reads as a dated fact.
 *
 * The scale spans min → max of every edge DATE (createdAt never stretches it). Bar
 * colour and label come from the first closed-vocabulary edge field through the SAME
 * `categorySlotOf` the map rings its pins with, so a scope is one colour on both.
 *
 * When NO edge carries any date, there is nothing for a date scale to say about the
 * links: the component falls back to the existing marker strip over `createdAt`
 * ({@link createdAtMarkersOf}) and an authoring hint.
 *
 * Positions are PERCENTAGES, applied as inline styles — Tailwind has no safelist, and a
 * value in jsdom is assertable where a class is only a string (the same reasons
 * `TIMELINE_ANATOMY` gives).
 */

import type { RelationshipSectionRow } from '../../api';
import {
  categorySlotOf,
  edgeCategoryOf,
  edgePeriodOf,
  isDated,
  type CategorySlot,
  type EdgePeriod,
} from '../linking/linkedRows';
import { counterpartTitle } from '../relationships/relationshipSectionModel';
import type { ViewRelationshipProfile } from '../types';
import {
  TIMELINE_SCALE_INSET_PCT,
  TIMELINE_SINGLE_MARKER_PCT,
  classifyTimeValue,
  type TimelineMarker,
} from './supportSectionModel';

/** How far the scale's ends sit in from the lane's ends, in percent. */
export const LANE_INSET_PCT = 2;

/** The narrowest a bar is drawn, in percent — a one-day period is still a bar. */
export const MIN_BAR_PCT = 1.5;

/** One thing drawn in a lane. */
export interface LaneItem {
  /** The edge's `relationshipId` — stable identity. */
  key: string;
  kind: 'bar' | 'marker' | 'undated';
  period: EdgePeriod;
  /** Left edge (a bar) or centre (a marker), in percent of the lane. */
  left: number;
  /** A bar's width in percent; `0` for markers. */
  width: number;
  category: string | null;
  slot: CategorySlot | null;
  row: RelationshipSectionRow;
}

/** One counterpart's lane. */
export interface TimelineLane {
  counterpartId: string;
  /** The counterpart's FIRST row — what the lane label links through. */
  row: RelationshipSectionRow;
  title: string;
  items: LaneItem[];
  /** The lane's earliest date, for the default order. */
  earliest: number | null;
}

/** One axis tick. */
export interface TimelineTick {
  year: number;
  position: number;
}

export interface RelationshipTimelineModel {
  lanes: TimelineLane[];
  /** Whether ANY edge carries a date. `false` is the marker-strip fallback. */
  dated: boolean;
  min: number | null;
  max: number | null;
  ticks: TimelineTick[];
}

/** Tick steps, in years — the first that keeps the axis at ≤ {@link MAX_TICKS} labels. */
const TICK_STEPS = [1, 2, 5, 10, 20, 25, 50, 100, 250, 500, 1000];
const MAX_TICKS = 8;

function scalePosition(timestamp: number, min: number, max: number): number {
  const span = max - min;
  if (span <= 0) return TIMELINE_SINGLE_MARKER_PCT;
  const track = 100 - LANE_INSET_PCT * 2;
  return LANE_INSET_PCT + ((timestamp - min) / span) * track;
}

/** Year ticks across the scale, in UTC (edge dates parse as UTC midnight). */
function ticksFor(min: number, max: number): TimelineTick[] {
  const first = new Date(min).getUTCFullYear();
  const last = new Date(max).getUTCFullYear();
  if (last <= first) return [{ year: first, position: scalePosition(min, min, max) }];
  const years = last - first;
  const step =
    TICK_STEPS.find((candidate) => years / candidate < MAX_TICKS) ??
    TICK_STEPS[TICK_STEPS.length - 1];
  const start = Math.ceil(first / step) * step;
  const ticks: TimelineTick[] = [];
  for (let year = start; year <= last; year += step) {
    const at = Date.UTC(year, 0, 1);
    if (at < min || at > max) continue;
    ticks.push({ year, position: scalePosition(at, min, max) });
  }
  return ticks;
}

/**
 * The lanes for these rows.
 *
 * Order: when the profile names a `sort` the server already ordered the rows, so lanes
 * keep first-appearance order; otherwise lanes order by their EARLIEST date (undated
 * lanes last), ties by first appearance — "sorted by profile sort, default first
 * startDate".
 */
export function relationshipTimelineOf(
  rows: readonly RelationshipSectionRow[],
  profile: ViewRelationshipProfile | null,
  categoryField: string | null,
  untitledLabel: string
): RelationshipTimelineModel {
  const periods = rows.map((row) => edgePeriodOf(row));
  const stamps: number[] = [];
  for (const period of periods) {
    if (period.start !== null) stamps.push(period.start);
    if (period.end !== null) stamps.push(period.end);
  }
  const dated = stamps.length > 0;
  const min = dated ? Math.min(...stamps) : null;
  const max = dated ? Math.max(...stamps) : null;

  const lanes = new Map<string, TimelineLane>();
  const order: string[] = [];
  rows.forEach((row, index) => {
    const id = row.counterpart.entityId || row.relationshipId;
    let lane = lanes.get(id);
    if (lane === undefined) {
      lane = {
        counterpartId: id,
        row,
        title: counterpartTitle(row, untitledLabel),
        items: [],
        earliest: null,
      };
      lanes.set(id, lane);
      order.push(id);
    }
    const period = periods[index];
    const category = edgeCategoryOf(row, categoryField);
    const slot =
      category !== null && categoryField !== null ? categorySlotOf(categoryField, category) : null;
    const base = { key: row.relationshipId, period, category, slot, row };
    if (min === null || max === null) {
      lane.items.push({ ...base, kind: 'undated', left: 100 - LANE_INSET_PCT, width: 0 });
      return;
    }
    if (period.start !== null && period.end !== null) {
      const left = scalePosition(period.start, min, max);
      const right = scalePosition(period.end, min, max);
      // Never wider than the lane: a minimum-width bar at the right end steps left.
      const width = Math.max(right - left, MIN_BAR_PCT);
      lane.items.push({
        ...base,
        kind: 'bar',
        left: Math.min(left, 100 - LANE_INSET_PCT - width),
        width,
      });
    } else if (isDated(period)) {
      lane.items.push({
        ...base,
        kind: 'marker',
        left: scalePosition((period.start ?? period.end) as number, min, max),
        width: 0,
      });
    } else {
      const created = classifyTimeValue(row.createdAt ?? null)?.timestamp;
      const at = created === undefined ? max : Math.min(Math.max(created, min), max);
      lane.items.push({ ...base, kind: 'undated', left: scalePosition(at, min, max), width: 0 });
    }
    const first = period.start ?? period.end;
    if (first !== null && (lane.earliest === null || first < lane.earliest)) lane.earliest = first;
  });

  const ordered = order.map((id) => lanes.get(id) as TimelineLane);
  if (!profile?.sort) {
    // Array.prototype.sort is stable, so equal keys keep first-appearance order.
    ordered.sort((a, b) => {
      if (a.earliest === b.earliest) return 0;
      if (a.earliest === null) return 1;
      if (b.earliest === null) return -1;
      return a.earliest - b.earliest;
    });
  }

  return {
    lanes: ordered,
    dated,
    min,
    max,
    ticks: min === null || max === null ? [] : ticksFor(min, max),
  };
}

/**
 * The FALLBACK: one marker per edge at its `createdAt`, labelled by its counterpart —
 * the existing strip's markers (`TimelineMarker`), so the component draws it with the
 * same anatomy. A row with no parseable `createdAt` has no position and is omitted.
 */
export function createdAtMarkersOf(
  rows: readonly RelationshipSectionRow[],
  untitledLabel: string
): TimelineMarker[] {
  const resolved = rows
    .map((row, order) => ({ row, order, time: classifyTimeValue(row.createdAt ?? null) }))
    .filter(
      (
        entry
      ): entry is {
        row: RelationshipSectionRow;
        order: number;
        time: NonNullable<typeof entry.time>;
      } => entry.time !== null
    )
    .sort((a, b) => a.time.timestamp - b.time.timestamp || a.order - b.order);
  if (resolved.length === 0) return [];
  const min = resolved[0].time.timestamp;
  const max = resolved[resolved.length - 1].time.timestamp;
  const span = max - min;
  const track = 100 - TIMELINE_SCALE_INSET_PCT * 2;
  return resolved.map(({ row, time }) => ({
    field: row.relationshipId,
    label: counterpartTitle(row, untitledLabel),
    kind: time.kind,
    iso: time.iso,
    timestamp: time.timestamp,
    position:
      span === 0
        ? TIMELINE_SINGLE_MARKER_PCT
        : TIMELINE_SCALE_INSET_PCT + ((time.timestamp - min) / span) * track,
  }));
}
