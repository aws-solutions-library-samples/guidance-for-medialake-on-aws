/**
 * The timeline's MARKER STRIP — a glyph rail plus a flowed label row — drawn from
 * already-positioned `TimelineMarker`s.
 *
 * Lifted out of `TimelineSection` unchanged in anatomy, because it now has two callers:
 * the page entity's own date fields, and the relationship timeline's FALLBACK (no edge
 * carries a date, so each link is placed at the moment it was made). Two
 * copies of this anatomy would be two answers to the collision handling below.
 *
 * ## TWO ROWS, and the split is the collision handling
 *
 * `DESIGN.md:234` — *"5px track, tinted-primary coverage fill, 13px ring markers;
 * **marker row** of mono timecodes + 9.5px labels"* — and
 * `mockups/key-entity-page-episode.html` implements exactly that: `.tlbar` is the rail
 * carrying absolutely-positioned glyphs at the true timestamps, `.tlrow` is a SEPARATE
 * flowed row of `flex:1; min-width:0` cells that ellipsise. Position lives on glyphs,
 * which can crowd harmlessly because they carry no text, and text lives in a flowed row
 * where every cell gets `1/n` of the width — clustered dates are the NORMAL case for a
 * date scale, and text positioned at its timestamp would overlap.
 *
 * The dimensions come from {@link TIMELINE_ANATOMY} as inline-style VALUES, so they are
 * assertable in jsdom (a load-bearing height once went unseen).
 *
 * Every marker is INFORMATIONAL: a `<span>`, never an anchor — see `TimelineSection`.
 */

import { clsx } from 'clsx';
import { formatDate } from '@/shared/utils';
import { TIMELINE_ANATOMY, localCalendarDate, type TimelineMarker } from './supportSectionModel';

/** Safe suffix for a per-marker testid — a field name may hold anything. */
function markerHandle(field: string): string {
  return field.replace(/[^A-Za-z0-9_-]/g, '_');
}

/**
 * One marker's date, formatted at the precision the payload actually stated.
 *
 * A **date-only** value goes through {@link localCalendarDate} first: `new
 * Date('2024-05-01')` is midnight UTC formatted locally, so it rendered the previous day
 * west of Greenwich (the `formatDate('2024')` bug one precision up). A
 * **datetime** names an instant, so it is formatted directly.
 */
function markerDateText(marker: TimelineMarker): string {
  if (marker.kind === 'date') {
    const local = localCalendarDate(marker.iso);
    return local === null ? marker.iso : formatDate(local) || marker.iso;
  }
  return formatDate(marker.iso) || marker.iso;
}

export interface TimelineStripProps {
  sectionId: string;
  markers: readonly TimelineMarker[];
  /** The marker row's accessible name. */
  label: string;
  /**
   * The testid PREFIX: `timeline` for the page entity's own dates (the long-standing
   * `timeline-{id}`, `timeline-track-{id}`, … handles), `timeline-linked` for the
   * relationship fallback, so a section drawing both never repeats an id.
   */
  testIdPrefix?: string;
}

export function TimelineStrip({
  sectionId,
  markers,
  label,
  testIdPrefix = 'timeline',
}: TimelineStripProps) {
  const first = markers[0];
  const last = markers[markers.length - 1];
  return (
    <div className="space-y-2" data-testid={`${testIdPrefix}-${sectionId}`}>
      {/*
        ROW ONE — the glyph rail. POSITION lives here, and only here. `aria-hidden`: every
        fact it carries visually is in the marker row below as text.
      */}
      <div
        aria-hidden="true"
        data-testid={`${testIdPrefix}-track-${sectionId}`}
        data-marker-count={markers.length}
        className="relative mx-1.5 mt-3 rounded-full bg-[var(--surface-border)]"
        style={{ height: `${TIMELINE_ANATOMY.trackPx}px` }}
      >
        {/*
          The coverage fill — DESIGN's "tinted-primary coverage fill" — over the COVERED
          range only (first marker → last). A single marker covers a point: no fill.
        */}
        {first !== undefined && last !== undefined && last.position > first.position ? (
          <span
            data-testid={`${testIdPrefix}-coverage-${sectionId}`}
            className="absolute inset-y-0 rounded-full bg-primary/25"
            style={{
              left: `${first.position}%`,
              width: `${last.position - first.position}%`,
            }}
          />
        ) : null}
        {markers.map((marker) => (
          /*
            The ring marker: `--ev-marker-ground` under `--ev-pin-ring`, the pair the theme
            derived for exactly this. 13px per the spine, centred on the rail by the derived
            offset, and on its timestamp by the transform.
          */
          <span
            key={marker.field}
            data-testid={`${testIdPrefix}-glyph-${sectionId}-${markerHandle(marker.field)}`}
            data-marker-position={marker.position}
            className="absolute -translate-x-1/2 rounded-full border-2 border-ev-pin-ring bg-ev-marker-ground"
            style={{
              left: `${marker.position}%`,
              top: `${TIMELINE_ANATOMY.glyphTopPx}px`,
              width: `${TIMELINE_ANATOMY.glyphPx}px`,
              height: `${TIMELINE_ANATOMY.glyphPx}px`,
            }}
          />
        ))}
      </div>
      {/*
        ROW TWO — the marker row. TEXT lives here, and it is FLOWED, never positioned.
        `role="list"` restated because Safari/VoiceOver drops the implicit role under
        `list-style: none`, and the order is the rail's order by construction.
      */}
      <ul
        role="list"
        aria-label={label}
        data-testid={`${testIdPrefix}-scale-${sectionId}`}
        data-marker-count={markers.length}
        className="flex list-none items-start justify-between gap-1"
      >
        {markers.map((marker) => (
          <li
            key={marker.field}
            data-testid={`${testIdPrefix}-marker-${sectionId}-${markerHandle(marker.field)}`}
            data-marker-kind={marker.kind}
            className="min-w-0 flex-1 text-center"
          >
            {/* A `<span>`, NOT an anchor — no marker has a target. */}
            <span
              data-testid={`${testIdPrefix}-marker-date-${sectionId}-${markerHandle(marker.field)}`}
              className="block truncate font-mono text-micro-1 font-bold text-text"
            >
              {markerDateText(marker)}
            </span>
            <span
              title={marker.label}
              className={clsx('block truncate text-micro-1 text-ev-micro-muted')}
            >
              {marker.label}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
