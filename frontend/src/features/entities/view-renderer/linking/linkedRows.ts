/**
 * What LINKED sections need to know about a relationship ROW, decidable without a DOM —
 * its period (for the brush), its category (for a pin ring or a bar colour), and the
 * literal classes a category paints with.
 *
 * One module because the map, the timeline and the relationship list must agree on all
 * three: "a scope is the same colour in both widgets" is only true if both ask the
 * same function, and "a pin dims when its edges lie outside the brush" is only honest if
 * the timeline drew the brush from the same parse of the same dates.
 *
 * `.ts`, not `.tsx`, so it spends none of the `react-refresh/only-export-components`
 * budget — and the class tables live here because a literal Tailwind class is DATA and
 * this repo has no safelist (an interpolated `ring-ev-cat-${n}` generates nothing).
 *
 * ## Which edge field is the CATEGORY
 *
 * The design reads "the first enum edge field". This module does not read edge field TYPES
 * yet — it is handed the section's profile and rows, not the contract — so the answer is
 * approximated in two passes, both in AUTHORED order:
 *
 * 1. a field whose closed vocabulary the client KNOWS ({@link KNOWN_EDGE_VOCABULARIES}) —
 *    `depictionScope` / `depictionType`, the seeded contracts' enums, with localized labels;
 * 2. otherwise a field whose values on these rows are all slug-shaped tags
 *    (`/^[A-Za-z0-9][A-Za-z0-9_-]*$/`, ≤ {@link EDGE_TAG_MAX_LENGTH}) with few distinct
 *    values — what an enum looks like on the wire. Free-text names (`note`, `description`)
 *    are never candidates, because a one-word note is slug-shaped too.
 *
 * Recorded as a residual: the relationship-type catalog now carries each contract's declared
 * edge fields (`edgeFields`), so pass 2 can be replaced by the
 * declared vocabulary — the link dialog and the builder already read it; this module does
 * not yet.
 */

import type { RelationshipSectionRow } from '../../api';
import { EDGE_TAG_MAX_LENGTH, classifyEdgeValue } from '../relationships/relationshipSectionModel';
import { classifyTimeValue, humanizePlaceType } from '../support/supportSectionModel';
import type { ViewRelationshipProfile } from '../types';

// Periods — what the brush compares

/** The edge fields that carry a link's period (part of its identity on the server). */
export const EDGE_START_FIELD = 'startDate';
export const EDGE_END_FIELD = 'endDate';

/**
 * One edge's period. Either end may be absent: a single-date edge is an INSTANT, an
 * undated edge has no period at all (and is never claimed to lie outside a brush).
 */
export interface EdgePeriod {
  /** Epoch ms of `startDate`, or `null`. Scale position only — never displayed. */
  start: number | null;
  end: number | null;
  /** The stated values, verbatim, so a renderer formats at the stated precision. */
  startIso: string | null;
  endIso: string | null;
}

/** A period brush, inclusive at both ends. `start ≤ end` by construction. */
export interface LinkBrush {
  start: number;
  end: number;
}

function timeOf(value: unknown): { timestamp: number; iso: string } | null {
  const parsed = classifyTimeValue(typeof value === 'string' ? value : null);
  return parsed === null ? null : { timestamp: parsed.timestamp, iso: parsed.iso };
}

/**
 * A row's `startDate → endDate`, parsed with the timeline's own date classifier so the
 * brush and the bars cannot disagree about what a date is. A reversed pair is normalised
 * (`start ≤ end`) rather than dropped: the dates are real, only their order is wrong.
 */
export function edgePeriodOf(row: RelationshipSectionRow): EdgePeriod {
  const start = timeOf(row.metadata?.[EDGE_START_FIELD]);
  const end = timeOf(row.metadata?.[EDGE_END_FIELD]);
  if (start !== null && end !== null && end.timestamp < start.timestamp) {
    return { start: end.timestamp, end: start.timestamp, startIso: end.iso, endIso: start.iso };
  }
  return {
    start: start?.timestamp ?? null,
    end: end?.timestamp ?? null,
    startIso: start?.iso ?? null,
    endIso: end?.iso ?? null,
  };
}

/** Whether a period carries any date at all. */
export function isDated(period: EdgePeriod): boolean {
  return period.start !== null || period.end !== null;
}

/**
 * Whether ONE period lies wholly outside the brush.
 *
 * An instant (one date) is its own start and end. An undated period is `false` — it
 * cannot be shown to lie outside anything, and dimming it would be a claim about dates
 * the link never carried.
 */
export function periodOutsideBrush(period: EdgePeriod, brush: LinkBrush): boolean {
  const start = period.start ?? period.end;
  const end = period.end ?? period.start;
  if (start === null || end === null) return false;
  return end < brush.start || start > brush.end;
}

/**
 * Whether a COUNTERPART (all of its edges) falls outside the brush — the dim/fade rule.
 *
 * True only when a brush is set, the counterpart has at least one period, and EVERY one
 * of them lies wholly outside it: a place used 2001–2003 and again in 2015 is inside a
 * 2014–2016 brush.
 */
export function isOutsideBrush(periods: readonly EdgePeriod[], brush: LinkBrush | null): boolean {
  if (brush === null || periods.length === 0) return false;
  return periods.every((period) => periodOutsideBrush(period, brush));
}

/** The brush a period selects (a bar's span; an instant brushes itself). `null` if undated. */
export function brushOfPeriod(period: EdgePeriod): LinkBrush | null {
  const start = period.start ?? period.end;
  const end = period.end ?? period.start;
  if (start === null || end === null) return null;
  return { start: Math.min(start, end), end: Math.max(start, end) };
}

// Categories — which edge field, which value, which colour

/**
 * Closed edge vocabularies the client knows by NAME, in their declared order, each value
 * mapped to its label key. Declared order is the SLOT order, so `depictionScope` paints
 * exterior / interior / establishing / aerial / full as ramp steps 1–5 everywhere.
 *
 * The keys are static strings so a missing locale entry is a parity failure, not a raw
 * key on screen.
 */
const EDGE_VALUE_LABEL_KEYS: Readonly<Record<string, Readonly<Record<string, string>>>> = {
  depictionScope: {
    exterior: 'VIEW_RENDERER.EDGE_VALUE.DEPICTION_SCOPE_EXTERIOR',
    interior: 'VIEW_RENDERER.EDGE_VALUE.DEPICTION_SCOPE_INTERIOR',
    establishing: 'VIEW_RENDERER.EDGE_VALUE.DEPICTION_SCOPE_ESTABLISHING',
    aerial: 'VIEW_RENDERER.EDGE_VALUE.DEPICTION_SCOPE_AERIAL',
    full: 'VIEW_RENDERER.EDGE_VALUE.DEPICTION_SCOPE_FULL',
  },
  depictionType: {
    depiction: 'VIEW_RENDERER.EDGE_VALUE.DEPICTION_TYPE_DEPICTION',
    portrayal: 'VIEW_RENDERER.EDGE_VALUE.DEPICTION_TYPE_PORTRAYAL',
  },
};

/** The known closed vocabularies, value lists in declared order. */
export const KNOWN_EDGE_VOCABULARIES: Readonly<Record<string, readonly string[]>> =
  Object.fromEntries(
    Object.entries(EDGE_VALUE_LABEL_KEYS).map(([field, labels]) => [field, Object.keys(labels)])
  );

/** Edge fields that are free text by convention and so are never a category. */
const FREE_TEXT_EDGE_FIELDS: ReadonlySet<string> = new Set([
  'note',
  'notes',
  'description',
  'comment',
  'comments',
  'creditedAs',
]);

/** What an enum value looks like on the wire: one slug-shaped token. */
const SLUG_SHAPE = /^[A-Za-z0-9][A-Za-z0-9_-]*$/;

/** More distinct values than this on one page is not a vocabulary worth a legend. */
export const CATEGORY_MAX_DISTINCT = 12;

/** The categorical ramp's step count — `--ev-cat-1..5` (asserted against the resolver). */
export const CATEGORY_SLOT_COUNT = 5;

/** One ramp step. */
export type CategorySlot = 1 | 2 | 3 | 4 | 5;

/** A row's value for `field`, trimmed, when it is a non-blank string. */
export function edgeCategoryOf(row: RelationshipSectionRow, field: string | null): string | null {
  if (field === null) return null;
  const value = row.metadata?.[field];
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed === '' ? null : trimmed;
}

function authoredEdgeFields(profile: ViewRelationshipProfile | null): string[] {
  const fields = profile?.edgeFields;
  if (!Array.isArray(fields)) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const field of fields) {
    if (typeof field !== 'string') continue;
    const key = field.trim();
    if (key === '' || seen.has(key)) continue;
    seen.add(key);
    out.push(key);
  }
  return out;
}

/** Whether `field`'s values on these rows look like a closed vocabulary. */
function looksEnumerated(field: string, rows: readonly RelationshipSectionRow[]): boolean {
  if (FREE_TEXT_EDGE_FIELDS.has(field)) return false;
  const distinct = new Set<string>();
  for (const row of rows) {
    const raw = row.metadata?.[field];
    if (raw === null || raw === undefined) continue;
    const cell = classifyEdgeValue(field, raw);
    if (cell.kind === 'absent') continue;
    // A date, a range or a sentence is not a category; nor is a number or a boolean.
    if (cell.kind !== 'tag' || typeof raw !== 'string') return false;
    const value = raw.trim();
    if (value.length > EDGE_TAG_MAX_LENGTH || !SLUG_SHAPE.test(value)) return false;
    distinct.add(value);
  }
  return distinct.size > 0 && distinct.size <= CATEGORY_MAX_DISTINCT;
}

/**
 * The edge field that categorises these rows, or `null` — see the module doc for the
 * two passes. Authored order decides within each pass.
 */
export function categoryFieldOf(
  profile: ViewRelationshipProfile | null,
  rows: readonly RelationshipSectionRow[]
): string | null {
  const fields = authoredEdgeFields(profile);
  const known = fields.find((field) => field in KNOWN_EDGE_VOCABULARIES);
  if (known !== undefined) return known;
  return fields.find((field) => looksEnumerated(field, rows)) ?? null;
}

/** FNV-1a — stable across runs, so an unknown value keeps its colour everywhere. */
function hashValue(value: string): number {
  let hash = 0x811c9dc5;
  for (let i = 0; i < value.length; i++) {
    hash ^= value.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash;
}

/**
 * THE category → colour function both widgets call ("a scope is the same colour in
 * both widgets").
 *
 * A known vocabulary takes its DECLARED index, so its values never collide. Any other
 * value hashes into the ramp: deterministic regardless of which rows a section happens to
 * hold, which is the property that matters when a 3-card list and a 25-pin map show
 * different subsets of the same relationship. Two unknown values may share a step; the
 * legend's text labels disambiguate, exactly as identity hues allow two tenant types to.
 */
export function categorySlotOf(field: string, value: string): CategorySlot {
  const vocabulary = KNOWN_EDGE_VOCABULARIES[field];
  const index = vocabulary?.indexOf(value) ?? -1;
  const step = index >= 0 ? index : hashValue(value);
  return ((step % CATEGORY_SLOT_COUNT) + 1) as CategorySlot;
}

/** The label key for a known vocabulary value, or `null` (humanize instead). */
export function edgeValueLabelKey(field: string, value: string): string | null {
  return EDGE_VALUE_LABEL_KEYS[field]?.[value] ?? null;
}

/**
 * A category value as a person reads it: the localized label for a known vocabulary,
 * otherwise the humanized value (`stand_in` → `Stand in`) — never a raw slug.
 *
 * @param t - the caller's translator, injected so this module stays free of `@/i18n`.
 */
export function edgeValueLabel(t: (key: string) => string, field: string, value: string): string {
  const key = edgeValueLabelKey(field, value);
  return key === null ? humanizePlaceType(value) : t(key);
}

/** One legend entry. */
export interface CategoryLegendEntry {
  value: string;
  slot: CategorySlot;
}

/** The legend for a categorised section. */
export interface CategoryLegend {
  field: string;
  /** At most {@link CATEGORY_SLOT_COUNT} entries — the ramp has five steps. */
  entries: CategoryLegendEntry[];
  /** Distinct values beyond the shown entries, folded into one "other" line. */
  otherCount: number;
}

/**
 * The distinct categories on these rows, for the legend — known vocabulary values in
 * declared order, others in first-appearance order. More than five collapse the tail into
 * "other" IN THE LEGEND ONLY: every pin keeps its own colour.
 */
export function categoryLegendOf(
  field: string | null,
  rows: readonly RelationshipSectionRow[]
): CategoryLegend | null {
  if (field === null) return null;
  const seen: string[] = [];
  for (const row of rows) {
    const value = edgeCategoryOf(row, field);
    if (value !== null && !seen.includes(value)) seen.push(value);
  }
  if (seen.length === 0) return null;
  const vocabulary = KNOWN_EDGE_VOCABULARIES[field] ?? [];
  const ordered = [
    ...vocabulary.filter((value) => seen.includes(value)),
    ...seen.filter((value) => !vocabulary.includes(value)),
  ];
  return {
    field,
    entries: ordered
      .slice(0, CATEGORY_SLOT_COUNT)
      .map((value) => ({ value, slot: categorySlotOf(field, value) })),
    otherCount: Math.max(0, ordered.length - CATEGORY_SLOT_COUNT),
  };
}

/**
 * The FACE of a numbered pin: the map's related pins and a linked card's pin badge both
 * wear it, so the number on a card reads as the pin it names. Add the category ring
 * (`ring-2` + {@link CATEGORY_RING_CLASS}) beside it.
 */
export const PIN_FACE_CLASS =
  'flex size-6 select-none items-center justify-center rounded-full border-2 border-ev-pin-ring bg-ev-marker-ground text-[10px] font-extrabold text-text';

/**
 * The literal classes a category paints with. LITERAL on purpose — see the module doc.
 * The ramp is non-text (3:1 on the marker ground): a ring, a swatch, a bar border and a
 * low-alpha bar fill. A category's TEXT is always `text-text` beside it.
 */
export const CATEGORY_RING_CLASS: Readonly<Record<CategorySlot, string>> = {
  1: 'ring-ev-cat-1',
  2: 'ring-ev-cat-2',
  3: 'ring-ev-cat-3',
  4: 'ring-ev-cat-4',
  5: 'ring-ev-cat-5',
};

export const CATEGORY_SWATCH_CLASS: Readonly<Record<CategorySlot, string>> = {
  1: 'bg-ev-cat-1',
  2: 'bg-ev-cat-2',
  3: 'bg-ev-cat-3',
  4: 'bg-ev-cat-4',
  5: 'bg-ev-cat-5',
};

export const CATEGORY_BAR_CLASS: Readonly<Record<CategorySlot, string>> = {
  1: 'border-ev-cat-1 bg-ev-cat-1/20',
  2: 'border-ev-cat-2 bg-ev-cat-2/20',
  3: 'border-ev-cat-3 bg-ev-cat-3/20',
  4: 'border-ev-cat-4 bg-ev-cat-4/20',
  5: 'border-ev-cat-5 bg-ev-cat-5/20',
};

/** The hollow marker an undated or instant edge draws, by slot (border only). */
export const CATEGORY_BORDER_CLASS: Readonly<Record<CategorySlot, string>> = {
  1: 'border-ev-cat-1',
  2: 'border-ev-cat-2',
  3: 'border-ev-cat-3',
  4: 'border-ev-cat-4',
  5: 'border-ev-cat-5',
};
