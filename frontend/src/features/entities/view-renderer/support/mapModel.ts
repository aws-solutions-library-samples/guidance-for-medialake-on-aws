/**
 * The map's MARKERS — pure, so the two sources and their numbering are table-testable
 * without a map.
 *
 * A `map` section has two sources, either or both:
 *
 * 1. the page entity's own `geoPoint` (`supportSectionModel.geoPointOf`) — the ANCHOR
 *    marker, the only one the location editor can drag;
 * 2. a `relationshipProfile` — the section's relationship rows, each carrying the
 *    `counterpart.geo` its type's geo display role projected. One NUMBERED pin per
 *    located COUNTERPART.
 *
 * ## One pin per counterpart, not per row
 *
 * A relationship row is an EDGE, and edge identity includes its dates, so one place used
 * 2009–2017 and again in 2021 is two rows with one counterpart. Two pins on one
 * coordinate would only ever draw as a cluster of one place, so rows are folded by
 * counterpart: the pin keeps every edge's period (the brush dims it only when ALL of them
 * lie outside), and its category is the first edge's. The requirement's own wording — "one numbered
 * pin per counterpart that has `geo`" — is the rule.
 *
 * Numbers are 1…n over the LOCATED counterparts in the section's row order, so the
 * numbering has no gaps where an unlocated counterpart sat.
 */

import type { RelationshipSectionRow } from '../../api';
import type { ViewRelationshipProfile } from '../types';
import {
  categorySlotOf,
  edgeCategoryOf,
  edgePeriodOf,
  type CategorySlot,
  type EdgePeriod,
} from '../linking/linkedRows';
import { counterpartTitle, isTombstone } from '../relationships/relationshipSectionModel';

/** The anchor marker's id. Never an entity id, so it cannot collide with a counterpart. */
export const ANCHOR_MARKER_ID = '__anchor__';

/** The default rows per page — the section route's own default. */
export const RELATED_PAGE_SIZE_DEFAULT = 25;

/** The section route's page-size ceiling — and so the most pins a map draws. */
export const RELATED_PAGE_SIZE_MAX = 100;

/**
 * How many relationship rows a map or a timeline reads: the profile's `pageSize`,
 * default 25, clamped to the route's 1…100 (a value outside it is a 400 that would take
 * the section down). No preview: a map's pins ARE the content, so it reads one full
 * page, and rows beyond it are not drawn — the card says so.
 */
export function relatedPageSizeOf(profile: ViewRelationshipProfile | null): number {
  const authored = profile?.pageSize;
  const size =
    typeof authored === 'number' && Number.isInteger(authored)
      ? authored
      : RELATED_PAGE_SIZE_DEFAULT;
  return Math.min(Math.max(size, 1), RELATED_PAGE_SIZE_MAX);
}

/** One pin a map draws. */
export interface MapMarker {
  /** The counterpart ENTITY id (the link bus's key), or {@link ANCHOR_MARKER_ID}. */
  id: string;
  lat: number;
  lon: number;
  /** The counterpart's title — the base of the pin's accessible name. */
  label: string;
  /** The page entity's own point. Exactly one marker may be the anchor. */
  anchor?: boolean;
  /** 1-based pin number (related pins only). */
  index?: number;
  /** The category VALUE (`exterior`), when the section is categorised. */
  category?: string | null;
  /** Its ramp step. */
  slot?: CategorySlot | null;
  /** Every edge's period, for the brush. Empty for the anchor. */
  periods?: EdgePeriod[];
}

const LAT_BOUND = 90;
const LON_BOUND = 180;

/** A projected `geo` as a point, re-checked rather than trusted (a document store). */
function geoOf(row: RelationshipSectionRow): { lat: number; lon: number } | null {
  const geo = row.counterpart.geo;
  if (geo === null || geo === undefined || typeof geo !== 'object') return null;
  const lat = Number(geo.lat);
  const lon = Number(geo.lon);
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
  if (Math.abs(lat) > LAT_BOUND || Math.abs(lon) > LON_BOUND) return null;
  return { lat, lon };
}

/** The related pins, and how many linked counterparts could not be placed. */
export interface RelatedPoints {
  markers: MapMarker[];
  /** Distinct live counterparts on the page of rows with NO plottable `geo`. */
  unlocated: number;
}

/**
 * One numbered pin per located counterpart, in row order — see the module doc.
 *
 * Tombstoned counterparts are skipped: a deleted place is not a place on the map, and
 * its row still renders (with the tombstone treatment) in any list bound beside it.
 *
 * @param categoryField - `linkedRows.categoryFieldOf`'s answer for these rows.
 * @param untitledLabel - the label for a counterpart with no title.
 */
export function relatedPointsOf(
  rows: readonly RelationshipSectionRow[],
  categoryField: string | null,
  untitledLabel: string
): RelatedPoints {
  const byCounterpart = new Map<string, MapMarker>();
  const unlocated = new Set<string>();
  for (const row of rows) {
    const id = row.counterpart.entityId;
    if (!id || isTombstone(row)) continue;
    const existing = byCounterpart.get(id);
    if (existing !== undefined) {
      existing.periods?.push(edgePeriodOf(row));
      if ((existing.category ?? null) === null && categoryField !== null) {
        const category = edgeCategoryOf(row, categoryField);
        if (category !== null) {
          existing.category = category;
          existing.slot = categorySlotOf(categoryField, category);
        }
      }
      continue;
    }
    const point = geoOf(row);
    if (point === null) {
      unlocated.add(id);
      continue;
    }
    const category = edgeCategoryOf(row, categoryField);
    byCounterpart.set(id, {
      id,
      ...point,
      label: counterpartTitle(row, untitledLabel),
      index: byCounterpart.size + 1,
      category,
      slot:
        category !== null && categoryField !== null
          ? categorySlotOf(categoryField, category)
          : null,
      periods: [edgePeriodOf(row)],
    });
  }
  return { markers: [...byCounterpart.values()], unlocated: unlocated.size };
}

/** The anchor marker for the page entity's own point. */
export function anchorMarkerOf(
  point: { lat: number; lon: number } | null,
  label: string
): MapMarker | null {
  return point === null
    ? null
    : { id: ANCHOR_MARKER_ID, lat: point.lat, lon: point.lon, label, anchor: true };
}
