/**
 * `timeline` — a DATE SCALE of informational markers (the design system's Episode scene strip).
 *
 * A thin key component: `supportSectionModel.ts` owns the algebra (resolution,
 * classification, ordering, positions), `SupportChrome.tsx` owns the two dashed
 * blocks, and what is left here is the order the pieces render in and which branch a
 * reader gets.
 *
 * ## Every marker is INFORMATIONAL, and that is not a shortcut
 *
 * The AC asks for markers that "deep-link to asset detail at the timecode where a
 * viewable asset exists (else informational)". The timecode half is structurally
 * unreachable on an entity page and the deep-link half has no target — four verified
 * blockers, written out in `supportSectionModel.ts`'s module doc — so the "else
 * informational" branch is the only one that exists.
 *
 * Two things this therefore does NOT do:
 *
 * - **it does not fabricate a target.** A marker is a `<span>`, never an `<a>`, and
 *   `__tests__/supportSections.test.tsx` asserts that by `tagName` rather than by an
 *   absent `href` (an absent attribute is also what a broken anchor has).
 * - **it does not link the marker to the PAGE entity.** A marker that navigates to
 *   the page you are already on is worse than an inert one: it looks like an
 *   affordance, costs a click, and answers nothing.
 *
 * ## TWO ROWS, and the split is the collision handling
 *
 * `DESIGN.md:234` — *"5px track, tinted-primary coverage fill, 13px ring markers;
 * **marker row** of mono timecodes + 9.5px labels"* — and
 * `mockups/key-entity-page-episode.html` implements exactly that: `.tlbar` is the rail
 * carrying absolutely-positioned glyphs at the true timestamps, `.tlrow` is a SEPARATE
 * `display:flex; justify-content:space-between` row of `flex:1; min-width:0` cells that
 * ellipsise. The spine and the mockup agree, and the AC's last clause requires matching
 * that composition.
 *
 * It is not only a composition: **the split is what stops clustered dates stacking into
 * illegibility.** Text positioned at its own timestamp overlaps its neighbours whenever
 * values cluster — five dates with four inside one week resolve to positions 8, 8.34,
 * 8.69, 9.03 and 92, so four labels land inside a single percentage point while each is
 * 14–29% of the track wide, at every viewport width. Clustered dates are the NORMAL case
 * for a date scale (a created date, a content date, an ingest date and a review date are
 * routinely the same week). Position therefore lives on glyphs, which can crowd
 * harmlessly because they carry no text, and text lives in a flowed row where every cell
 * gets `1/n` of the width.
 *
 * The dimensions come from {@link TIMELINE_ANATOMY} as inline-style VALUES, so the 5px
 * rail, the 13px glyph and the offset that centres one on the other are assertable in
 * jsdom rather than being a docstring claim — a load-bearing height pinned only by a
 * docstring once survived being tripled. Nothing here reserves a container
 * height: after the split the rail states its own 5px and the marker row flows.
 *
 * ## `renderer: 'timeline'` on a `relationship-list` section is a DIFFERENT path
 *
 * That value is legal in the contract and already shipped: `rendererOf` degrades it to
 * a list with one logged warning, because a list of the same rows is the honest
 * degrade. This component is the `component: 'timeline'` KEY. The two are deliberately
 * NOT unified — one reads the entity's own date fields with zero requests, the other
 * reads a relationship page — and unifying them is recorded as a residual rather than
 * attempted here.
 *
 * ## Zero requests
 *
 * A timeline reads the page entity, which is already one of the three page-open reads
 * It issues nothing of its own, which is what `hierarchy-cards` established
 * and what `__tests__/supportSections.test.tsx` pins by asserting the whole request
 * list.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { formatDate } from '@/shared/utils';
import { humanizeFieldName } from '../../components/entity-metadata-model';
import { Skeleton } from '@/shared/components/ui/primitives';
import type { ViewComponentProps } from '../componentContract';
import { sectionSkeletonItemsHeight } from '../sectionSkeletons';
import { SupportEmptyBlock, SupportGapBlock } from './SupportChrome';
import {
  TIMELINE_ANATOMY,
  boundFieldNames,
  localCalendarDate,
  timelineMarkers,
  type TimelineMarker,
} from './supportSectionModel';

/** Safe suffix for a per-marker testid — a field name may hold anything. */
function markerHandle(field: string): string {
  return field.replace(/[^A-Za-z0-9_-]/g, '_');
}

/**
 * One marker's date, formatted at the precision the payload actually stated.
 *
 * A **date-only** value goes through {@link localCalendarDate} first. `formatDate`
 * is `Intl.format(new Date(value))`, and `new Date('2024-05-01')` is midnight **UTC**
 * formatted **locally**, so a date-only marker rendered the previous day in every
 * negative-offset timezone — the `formatDate('2024')` bug one precision up.
 *
 * A **datetime** names an instant, so its local calendar date is a fact about the
 * reader's timezone rather than a shift, and it is formatted directly.
 */
function markerDateText(marker: TimelineMarker): string {
  if (marker.kind === 'date') {
    const local = localCalendarDate(marker.iso);
    return local === null ? marker.iso : formatDate(local) || marker.iso;
  }
  return formatDate(marker.iso) || marker.iso;
}

export function TimelineSection({ section, entity }: ViewComponentProps) {
  const { t } = useI18n('entities');

  /*
    BRANCH ORDER IS LOAD-BEARING, and resolution comes LAST.

    `timelineMarkers` both resolves and REPORTS: when a bound field produces no marker
    it logs, once per section. So calling it above the entity gate meant every timeline
    with bound fields logged "these bindings resolved to nothing a date scale can place"
    naming EVERY bound field on every cold page open — the entity read runs in parallel
    with resolution by design, so in that window every field resolves to `null`
    and drops as `unresolvable` — and then rendered them all correctly one tick later.

    Worse, the dedupe key is module-level: the false cold-open report suppressed the
    accurate one that came after the entity landed, so the single authoring mistake this
    log exists to diagnose was reported with the wrong reason and no values.

    Decision 1 says nothing may be CLAIMED about an unanswered read; the same applies to
    what is REPORTED about one. Hence: bound-field names (no entity needed) → the
    unbound gate → the entity gate → resolution → the empty gate.
  */
  const fields = boundFieldNames(section);

  // No bound fields at all — the honest AUTHORING gap. `bindings.fields` is the only
  // channel a timeline has (`section` is `additionalProperties: false` and there is no
  // timeline profile), so with none there is nothing to resolve and nothing to say
  // beyond "bind some dates".
  if (fields.length === 0) {
    return (
      <SupportGapBlock
        testId={`timeline-unbound-${section.id}`}
        title={t('VIEW_RENDERER.TIMELINE_UNBOUND')}
        description={t('VIEW_RENDERER.TIMELINE_UNBOUND_DESC')}
      />
    );
  }

  /*
    The entity has not landed — NOT an empty state.

    The page-open fan-out runs the entity read in parallel with view resolution, so a section renders
    before the payload arrives and every binding resolves to `null` in that window.
    Drawing "no dates to plot" there is a settled claim about an unanswered read, which
    is the exact shape of the false green four stories of this epic have shipped. So
    the absence of an answer gets a placeholder, and only a LANDED entity may produce
    the empty state.

    `sectionSkeletonItemsHeight`, not `sectionSkeletonHeight`, because
    a mounted component's own placeholder must not re-reserve a chrome addend it is
    already drawing. `timeline` is `mode: 'static'` with no addend, so the two are
    equal today and this call is what keeps the rule true if one is ever added.
  */
  if (entity === undefined) {
    return (
      <div data-testid={`timeline-pending-${section.id}`}>
        <Skeleton variant="rectangular" height={`${sectionSkeletonItemsHeight(section)}px`} />
      </div>
    );
  }

  // Only now: the entity has landed, so a drop is a fact about the DATA rather than
  // about the read, and reporting one is honest.
  const scale = timelineMarkers(section, entity, humanizeFieldName);

  // Bound, settled, and nothing a date scale can place. Distinct from the gap above:
  // the author did their part and the data has not.
  if (scale.markers.length === 0) {
    return (
      <SupportEmptyBlock
        testId={`timeline-empty-${section.id}`}
        title={t('VIEW_RENDERER.TIMELINE_EMPTY')}
        description={t('VIEW_RENDERER.TIMELINE_EMPTY_DESC')}
      />
    );
  }

  const first = scale.markers[0];
  const last = scale.markers[scale.markers.length - 1];

  return (
    <div className="space-y-2" data-testid={`timeline-${section.id}`}>
      {/*
        ROW ONE — the glyph rail. POSITION lives here, and only here.

        `aria-hidden`: every fact the rail carries visually (which dates, in which
        order) is in the marker row below as text, so an announced rail would be a
        second reading of the same list.

        The geometry is inline rather than classed because Tailwind has no safelist in
        this repo (an interpolated `left-[${pct}%]` produces nothing at all), and
        because jsdom stores inline properties while resolving no classes — so the
        VALUES are assertable. `TIMELINE_ANATOMY` derives the glyph's offset from the
        two dimensions rather than pasting it, so the alignment cannot drift.
      */}
      <div
        aria-hidden="true"
        data-testid={`timeline-track-${section.id}`}
        data-marker-count={scale.markers.length}
        className="relative mx-1.5 mt-3 rounded-full bg-[var(--surface-border)]"
        style={{ height: `${TIMELINE_ANATOMY.trackPx}px` }}
      >
        {/*
          The coverage fill — DESIGN's "tinted-primary coverage fill". It spans the
          COVERED range (first marker → last marker), which is the only span the scale
          actually knows something about; a fill to both ends would tint the inset the
          markers deliberately do not reach. A single marker covers a point, so there
          is nothing to fill and the element is not drawn.
        */}
        {last.position > first.position ? (
          <span
            data-testid={`timeline-coverage-${section.id}`}
            className="absolute inset-y-0 rounded-full bg-primary/25"
            style={{
              left: `${first.position}%`,
              width: `${last.position - first.position}%`,
            }}
          />
        ) : null}
        {scale.markers.map((marker) => (
          /*
            The ring marker: `--ev-marker-ground` under `--ev-pin-ring`, the pair
            the theme derives for exactly this and which had no consumer before this. The
            ring is where the 3:1 obligation lives (a ground fill carries none), so the
            ring is what draws the boundary.

            13px per the spine, centred on the rail by the derived offset, and centred
            on its own timestamp by the transform. Glyphs may crowd — clustered dates
            are the normal case for a date scale — and crowding is harmless here
            precisely because they carry no text.
          */
          <span
            key={marker.field}
            data-testid={`timeline-glyph-${section.id}-${markerHandle(marker.field)}`}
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

        This split is the composition `DESIGN.md:234` specifies ("marker row of mono
        timecodes + 9.5px labels") and the one `key-entity-page-episode.html` implements
        (`.tlrow` / `.tlc`: `display:flex; justify-content:space-between`, cells at
        `flex:1; min-width:0` with `text-overflow: ellipsis`). **It is also the
        collision handling.** Text positioned at its timestamp overlaps its neighbours
        whenever dates cluster — four dates in one week land inside ~1 percentage point
        of each other while each label is 14–29% of the track wide — and clustered dates
        are the normal case, not the edge case. In a flowed row every cell gets `1/n` of
        the width whatever the timestamps do.

        A `<ul>` because the markers are a set of peers in a stated order, which is what
        a screen reader needs to hear; the order is the glyph rail's order by
        construction, since both map the same timestamp-sorted array.

        `role="list"` is what KEEPS that true. Safari with VoiceOver drops the implicit
        `list` role when `list-style: none` is applied, which is exactly the "set of
        peers in a stated order" the paragraph above depends on — and it would take the
        `aria-label` with it, since a label on a generic container announces nothing
        useful. `list-none` is here because the flowed row must not draw bullets, so the
        role has to be restated explicitly (five precedents in this repo, including
        `StepTimeline.tsx` and `QueueSidebar.tsx`).
      */}
      <ul
        role="list"
        aria-label={t('VIEW_RENDERER.TIMELINE_SCALE_LABEL')}
        data-testid={`timeline-scale-${section.id}`}
        data-marker-count={scale.markers.length}
        className="flex list-none items-start justify-between gap-1"
      >
        {scale.markers.map((marker) => (
          <li
            key={marker.field}
            data-testid={`timeline-marker-${section.id}-${markerHandle(marker.field)}`}
            data-marker-kind={marker.kind}
            className="min-w-0 flex-1 text-center"
          >
            {/*
              A `<span>`, NOT an anchor. See the module doc: no marker can carry a
              timecode and nothing pairs a time with an asset id, so there is no
              target — and a link to the page you are on is worse than none.
            */}
            <span
              data-testid={`timeline-marker-date-${section.id}-${markerHandle(marker.field)}`}
              className="block truncate font-mono text-micro-1 font-bold text-text"
            >
              {markerDateText(marker)}
            </span>
            <span title={marker.label} className="block truncate text-micro-1 text-ev-micro-muted">
              {marker.label}
            </span>
          </li>
        ))}
      </ul>
      {scale.dropped.length > 0 ? (
        // The AC's "malformed values omit per row", said out loud. The surviving
        // markers are above; this names what was dropped so the omission is not
        // silent. One line, whatever the count — the detail is in the logged warning.
        <p
          data-testid={`timeline-dropped-${section.id}`}
          data-dropped-count={scale.dropped.length}
          className={clsx('text-micro-1 text-ev-micro-muted')}
        >
          {t('VIEW_RENDERER.TIMELINE_DROPPED', { count: scale.dropped.length })}
        </p>
      ) : null}
    </div>
  );
}
