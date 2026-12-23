/**
 * ContentRegion — the jump bar plus the one combined section scroll.
 *
 * This is where the two arrangements differ (DESIGN → Layout & Spacing):
 *
 * - **`rail`** ("Arrangement A"): bands stack their members full-width, sections
 *   `margin-bottom: 28px`, scroll pad `14px 2px 24px`. The 300px column beside it
 *   is `IdentityRail`.
 * - **`stacked`** ("Arrangement B"): each band renders its OWN two-column zone grid
 *   (`1fr 1fr`, gap 16px, `align-items: start`, cards `margin-bottom: 16px`); a
 *   groupless stacked view renders ONE page-level zone grid.
 *
 * ## Two invariants this file must not break
 *
 * 1. The `contentRegion` ref and `data-testid="entity-view-content-region"` stay on
 *    the element that contains **all** content-region sections.
 *    `observeContentRegionLcp` attributes LCP by DOM containment — a section
 *    rendered outside that element silently stops being attributed. The jump bar is
 *    a SIBLING above it rather than a child, so bar text can never win the region's
 *    LCP.
 * 2. `visibleSections()` upstream is the only visibility filter and the only id
 *    dedupe. Everything here reads a `LayoutPartition` computed from its output.
 *
 * ## The empty content region, re-decided
 *
 * The original rule was `sections.length === 0 → EmptyContentRegion`. With a rail in
 * play that is wrong: a populated rail with zero content sections is not an empty
 * page. So "empty" now means *the content region* is empty, and the rail renders
 * independently of it. The empty state still renders INSIDE the region (as 1.9 did),
 * so LCP attribution and the testid handle are unaffected.
 *
 * ## Responsive is pure CSS
 *
 * `grid-cols-1 @min-[1024px]:grid-cols-2` for zones, `flex-col @min-[1024px]:flex-row` for the rail
 * (owned by the caller), `overflow-x-auto` on the bar. No `matchMedia`, no layout
 * state, no JS breakpoints.
 */

import {
  useCallback,
  useLayoutEffect,
  useMemo,
  useState,
  type ReactNode,
  type RefObject,
} from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { useRelationshipTypes, type ContextSummary } from '../api';
import type { Entity } from '../types';
import { groupAnchorId, PAGE_CONTAINER_CLASS } from './anchors';
import { GroupBand } from './GroupBand';
import { BandCountContext } from './bandCounts';
import { bandChipCounts, bandEchoedCounts, needsRelationshipCatalog } from './groupCounts';
import { JumpBar } from './JumpBar';
import {
  contentSectionOrder,
  isContentRegionEmpty,
  resolveRegionColumns,
  shouldRenderJumpBar,
  zoneRows,
  type LayoutPartition,
  type SectionBand,
} from './layout';
import { EAGER_SECTION_COUNT, LazySection } from './LazySection';
import { useHiddenSectionIds } from './SectionVisibilityContext';
import type { ViewTelemetryContext } from './telemetry';
import { scrollBehaviorFor, usePrefersReducedMotion } from '@/hooks/usePrefersReducedMotion';
import { scrollSpyRootMargin, useScrollSpy } from './useScrollSpy';
import type { ViewArrangement, ViewColumns, ViewSectionDefinition, ViewZone } from './types';

/**
 * The content region has nothing to render: no sections, or every one of them is
 * `visible: false`, or every one of them is in the rail.
 *
 * A configured-but-empty page is a real authoring outcome (the API accepts a
 * definition with an empty `sections` array), and the per-section "never blank"
 * discipline does not cover it.
 */
export function EmptyContentRegion() {
  const { t } = useI18n('entities');
  return (
    <div
      className="rounded-lg border border-dashed border-[var(--surface-border)] bg-[var(--surface-bg)] p-6"
      data-testid="entity-view-empty"
    >
      <p className="text-sm font-medium text-text-secondary">{t('VIEW_RENDERER.NO_SECTIONS')}</p>
      <p className="mt-1 text-micro-1 text-ev-micro-muted">{t('VIEW_RENDERER.NO_SECTIONS_DESC')}</p>
    </div>
  );
}

/**
 * A grid's template for the columns that have something visible. Literal class strings only:
 * Tailwind has no safelist in this repo, so a template built from a variable would not exist.
 * Below the page's one breakpoint every preset is one column; fewer than two live columns
 * is the zone collapse and is one column at every width.
 */
function gridClass(columns: ViewColumns, live: number): string {
  if (live < 2) return 'grid-cols-1';
  if (columns === 'three') {
    return live === 3
      ? 'grid-cols-1 @min-[1024px]:grid-cols-3'
      : 'grid-cols-1 @min-[1024px]:grid-cols-2';
  }
  if (columns === 'wide-left') {
    return 'grid-cols-1 @min-[1024px]:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]';
  }
  if (columns === 'wide-right') {
    return 'grid-cols-1 @min-[1024px]:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]';
  }
  return 'grid-cols-1 @min-[1024px]:grid-cols-2';
}

/** Where a two-column-wide section starts in a three-column row (`start` 1 or 2). */
const SPAN_PLACEMENT_CLASS: Record<1 | 2, string> = {
  1: '@min-[1024px]:col-span-2 @min-[1024px]:col-start-1',
  2: '@min-[1024px]:col-span-2 @min-[1024px]:col-start-2',
};

/** Where the one free column of that row sits. */
const FREE_PLACEMENT_CLASS: Record<'a' | 'c', string> = {
  a: '@min-[1024px]:col-start-1',
  c: '@min-[1024px]:col-start-3',
};

interface ContentRegionProps {
  partition: LayoutPartition;
  arrangement: ViewArrangement;
  entityId: string;
  entity?: Entity;
  summary?: ContextSummary;
  telemetry: ViewTelemetryContext;
  /** Owned by `EntityViewRoute` — the LCP attribution container. */
  contentRegionRef: RefObject<HTMLDivElement | null>;
  className?: string;
  /**
   * Fixed chrome above this surface, in px — the scrollspy's top inset. Defaults to the
   * reader's app chrome; the view builder's preview passes 0. See `scrollSpyRootMargin`.
   */
  topChromePx?: number;
  /** The page-level zone grid's column preset (`body.columns`). */
  columns?: ViewColumns;
}

export function ContentRegion({
  partition,
  arrangement,
  entityId,
  entity,
  summary,
  telemetry,
  contentRegionRef,
  className,
  topChromePx,
  columns,
}: ContentRegionProps) {
  const { bands, leading, ungrouped } = partition;
  const isStacked = arrangement === 'stacked';

  /*
    The relationship-type catalog, for the badges only.

    A single-direction relationship section and its jump chip have to agree, and the
    direction is DERIVED from this catalog (`resolveDirection`) — so the
    badge needs the same input the section read used or a type with edges both ways
    makes them disagree.

    Not a new page-open read: it is the shared 5-minute-cached
    `entityKeys.custom('relationship-types')` query the relationship sections and the
    link dialog already issue, and it is never `enabled`-gated on another query's
    DATA — only on the DEFINITION, which this render already has in hand.

    That gate is `needsRelationshipCatalog`: only the derived-direction arms
    (`relationship-list` / `relationship-table`) consult the catalog to produce a
    badge, so a page whose bands are all metadata sections was fetching a catalog
    nothing on it could read. When the gate is closed no badge depends on the
    catalog, so a disabled observer reporting `pending` forever cannot cost a badge
    that should have rendered — and React Query dedupes observers, so the sections'
    own copies of this hook still resolve on a page that has one.
  */
  const needsCatalog = useMemo(() => needsRelationshipCatalog(bands), [bands]);
  const { data: relationshipTypes } = useRelationshipTypes({ enabled: needsCatalog });
  const chipCounts = useMemo(
    () => bandChipCounts(bands, summary, relationshipTypes),
    [bands, summary, relationshipTypes]
  );
  const hiddenIds = useHiddenSectionIds();
  // A band whose every section has taken itself off the page leaves no chip, no anchor and no
  // scrollspy target. Its sections stay mounted (see `SectionVisibilityContext`).
  const isBandHidden = useCallback(
    (band: SectionBand) =>
      band.sections.length > 0 && band.sections.every((section) => hiddenIds.has(section.id)),
    [hiddenIds]
  );
  const liveBands = useMemo(
    () => bands.filter((band) => !isBandHidden(band)),
    [bands, isBandHidden]
  );
  const showBar = shouldRenderJumpBar(liveBands);
  // Sections whose own count line would only repeat their band's number, in the band's
  // heading or in its jump bar chip (`bandCounts.ts`).
  const echoedCounts = useMemo(
    () => bandEchoedCounts(bands, summary, relationshipTypes, (id) => hiddenIds.has(id), showBar),
    [bands, summary, relationshipTypes, hiddenIds, showBar]
  );
  const anchorIds = useMemo(
    () => liveBands.map((band) => groupAnchorId(band.group.id)),
    [liveBands]
  );

  const [revealedIds, setRevealedIds] = useState<ReadonlySet<string>>(() => new Set<string>());

  /**
   * Anchor-hosting sections that have arrived after first paint.
   *
   * The scrollspy resolves its targets by id, and exactly ONE class of anchor
   * element is not stable: a single-section group's, which lives on the section's
   * skeleton while deferred and on its `<h2>` once mounted. Only those arrivals
   * need the observer re-established — so `LazySection` reports a settle only when
   * it hosts a group anchor AND was deferred (see its `onSettled` effect), and the
   * revision counts those ids rather than every deferred mount on the page.
   *
   * The earlier `settleCount + revealedIds.size` rebuilt the observer once per
   * deferred section, and every rebuild re-delivers initial entries, which can
   * move `aria-current` while the reader has not scrolled.
   */
  const [settledAnchorIds, setSettledAnchorIds] = useState<ReadonlySet<string>>(
    () => new Set<string>()
  );
  const onSettled = useCallback((sectionId: string) => {
    setSettledAnchorIds((previous) =>
      previous.has(sectionId) ? previous : new Set(previous).add(sectionId)
    );
  }, []);
  const revision = settledAnchorIds.size;

  const activeAnchorId = useScrollSpy(anchorIds, {
    revision,
    rootMargin: scrollSpyRootMargin(topChromePx),
  });
  const activeGroupId = useMemo(() => {
    const band = liveBands.find((entry) => groupAnchorId(entry.group.id) === activeAnchorId);
    return band?.group.id ?? null;
  }, [activeAnchorId, liveBands]);

  const prefersReducedMotion = usePrefersReducedMotion();

  /**
   * The anchor a chip activation still owes a focus move to.
   *
   * A fresh object per activation, so clicking the same chip twice re-runs the
   * effect below. `null` outside an activation.
   */
  const [pendingFocus, setPendingFocus] = useState<{ anchorId: string } | null>(null);

  /**
   * Move focus AFTER the reveal has committed — never synchronously in the click
   * handler.
   *
   * For a deferred single-section group the element answering the anchor id at
   * click time is the section's SKELETON. The same click reveals the section, and
   * React replaces the skeleton with the mounted section in that commit, so a
   * synchronous `focus()` lands on a node that is about to leave the document and
   * focus falls to `<body>` — the activation scrolls but announces nothing, for
   * exactly the shape (a below-fold solo group) a reader is most likely to jump to.
   *
   * Resolving the id again in a layout effect is what makes the two shapes
   * uniform: a multi-section group's band element is the same node before and
   * after, and a single-section group's is the `<h2>` that replaced its skeleton.
   * Layout effect rather than `useEffect` so focus lands before the browser paints
   * the revealed section.
   */
  useLayoutEffect(() => {
    if (pendingFocus === null) return;
    document.getElementById(pendingFocus.anchorId)?.focus({ preventScroll: true });
  }, [pendingFocus]);

  /**
   * Chip activation: reveal the target group's sections AND scroll, in one
   * handler. The scroll runs against the pre-mount DOM, which is what
   * "scrolls immediately and loads on arrival" means; the focus is deferred one
   * commit (see above), which is what makes it land on an element that survives.
   */
  const onActivate = useCallback(
    (groupId: string) => {
      const band = bands.find((entry) => entry.group.id === groupId);
      if (!band) return;
      const anchorId = groupAnchorId(groupId);
      setRevealedIds((previous) => {
        const next = new Set(previous);
        for (const section of band.sections) next.add(section.id);
        return next;
      });
      setPendingFocus({ anchorId });
      // Optional call: jsdom does not implement `scrollIntoView`, and a missing
      // scroll must not take the focus move down with it (the `VersionDeck`
      // precedent). Focus is the half that actually conveys the target.
      document.getElementById(anchorId)?.scrollIntoView?.({
        block: 'start',
        behavior: scrollBehaviorFor(prefersReducedMotion),
      });
    },
    [bands, prefersReducedMotion]
  );

  // --- Lazy-load gate -----------------------------------------------------
  const documentOrder = useMemo(() => contentSectionOrder(partition), [partition]);
  const eagerIds = useMemo(
    () => new Set(documentOrder.slice(0, EAGER_SECTION_COUNT).map((section) => section.id)),
    [documentOrder]
  );

  const renderSection = useCallback(
    (
      section: ViewSectionDefinition,
      options?: { anchorId?: string; anchorLabel?: string; className?: string }
    ) => (
      <LazySection
        key={section.id}
        section={section}
        entityId={entityId}
        entity={entity}
        summary={summary}
        telemetry={telemetry}
        anchorId={options?.anchorId}
        anchorLabel={options?.anchorLabel}
        eager={eagerIds.has(section.id)}
        revealed={revealedIds.has(section.id)}
        onSettled={onSettled}
        className={options?.className}
      />
    ),
    [eagerIds, entity, entityId, onSettled, revealedIds, summary, telemetry]
  );

  const sectionGap = isStacked ? 'mb-4 last:mb-0' : 'mb-7 last:mb-0';

  const grouped = bands.length > 0;
  /**
   * The preset a region is laid out with, or `null` when it keeps the plain single-column
   * list it always had: a `rail` region that states no preset, zone or span (see
   * `resolveRegionColumns`). A `stacked` region always has a grid.
   */
  const zoneColumnsFor = useCallback(
    (sections: readonly ViewSectionDefinition[], preset: ViewColumns | undefined) => {
      const resolved = resolveRegionColumns(sections, preset, arrangement);
      return isStacked || resolved !== 'one' ? resolved : null;
    },
    [arrangement, isStacked]
  );

  /**
   * A region's flow as zone-grid rows under `columns`, honouring zones and spans and
   * collapsing dead columns.
   *
   * A `rail` view's region measures its OWN width for the grid's breakpoint (the page root
   * is wider than the region by the rail), so the rows sit in a container of their own there.
   */
  const renderZoneRows = useCallback(
    (sections: readonly ViewSectionDefinition[], columns: ViewColumns): ReactNode => {
      const isVisible = (section: ViewSectionDefinition) => !hiddenIds.has(section.id);
      const cell = (key: string, testId: string, content: ViewSectionDefinition[], extra = '') => {
        const shown = content.filter(isVisible).length;
        return content.length > 0 ? (
          <div
            key={key}
            hidden={shown === 0}
            data-testid={testId}
            className={clsx(PAGE_CONTAINER_CLASS, extra)}
          >
            {content.map((section) => renderSection(section, { className: 'mb-4 last:mb-0' }))}
          </div>
        ) : null;
      };

      const rows = zoneRows(sections, columns).map((row, index) => {
        if (row.kind === 'full') {
          return (
            <div key={`full-${index}`} className="mb-4 last:mb-0" data-testid="view-zone-full">
              {row.sections.map((section) =>
                renderSection(section, { className: 'mb-4 last:mb-0' })
              )}
            </div>
          );
        }

        if (row.kind === 'span') {
          // A section spanning two of three columns, with the one free column beside it.
          // A free column with nothing visible collapses and the section takes the row, the
          // same collapse a zone grid applies to a dead zone.
          const sectionShown = isVisible(row.section);
          const restShown = row.rest.some(isVisible);
          const together = sectionShown && restShown;
          const spanning = (
            <div
              key="span"
              hidden={!sectionShown}
              data-testid="view-zone-span-section"
              className={clsx(PAGE_CONTAINER_CLASS, together && SPAN_PLACEMENT_CLASS[row.start])}
            >
              {renderSection(row.section, { className: 'mb-4 last:mb-0' })}
            </div>
          );
          const rest = cell(
            'rest',
            `view-zone-${row.freeZone}`,
            row.rest,
            together ? FREE_PLACEMENT_CLASS[row.freeZone] : undefined
          );
          return (
            <div
              key={`span-${index}`}
              hidden={!sectionShown && !restShown}
              data-testid="view-zone-grid"
              data-zone-collapsed={together ? 'false' : 'true'}
              className={clsx(
                'mb-4 grid items-start gap-4 last:mb-0',
                together ? 'grid-cols-1 @min-[1024px]:grid-cols-3' : 'grid-cols-1'
              )}
            >
              {/* DOM order is reading order: a free column on the LEFT comes first. */}
              {row.freeZone === 'a' ? rest : null}
              {spanning}
              {row.freeZone === 'c' ? rest : null}
            </div>
          );
        }

        // Zone collapse: zones carry no chrome of their own, so reflowing to
        // fewer columns IS "collapses entirely and renders no chrome".
        const stacks: [ViewZone, ViewSectionDefinition[]][] = [
          ['a', row.a],
          ['b', row.b],
          ...(row.c ? ([['c', row.c]] as [ViewZone, ViewSectionDefinition[]][]) : []),
        ];
        const live = stacks.filter(([, content]) => content.some(isVisible)).length;
        const collapsed = live < 2;
        return (
          <div
            key={`zones-${index}`}
            hidden={live === 0}
            data-testid="view-zone-grid"
            data-zone-collapsed={collapsed ? 'true' : 'false'}
            data-columns={columns}
            className={clsx('mb-4 grid items-start gap-4 last:mb-0', gridClass(columns, live))}
          >
            {/*
              Each zone is its OWN container query context (`PAGE_CONTAINER_CLASS`), which is
              the difference between a card grid sized for the zone and one sized for the page.
              Container queries resolve against the nearest container-type ancestor, and that
              was the page wrapper — so a section in a HALF-width zone picked the full-width
              column count and drew cards at roughly half size: 130px beside a full-width
              section's 276px, on one page, from one ladder. The zone grid's own
              `@min-[1024px]` stays outside these elements, so it still measures the region.
            */}
            {stacks.map(([zone, content]) => cell(zone, `view-zone-${zone}`, content))}
          </div>
        );
      });

      return arrangement === 'rail' ? (
        <div className={PAGE_CONTAINER_CLASS} data-testid="view-zone-region">
          {rows}
        </div>
      ) : (
        rows
      );
    },
    [arrangement, hiddenIds, renderSection]
  );

  const renderBand = useCallback(
    (band: SectionBand): ReactNode => {
      const anchorId = groupAnchorId(band.group.id);
      // A single-section group's header collapses into the section's own heading
      // — no band element at all (DESIGN → group header). `anchorLabel` names the
      // skeleton that stands in for that heading while the section is deferred:
      // the band label it replaces is gone, so without it the chip's target has
      // no accessible name at all.
      if (band.sections.length === 1) {
        return renderSection(band.sections[0], {
          anchorId,
          anchorLabel: band.group.label || band.group.id,
          className: 'mb-7 last:mb-0',
        });
      }
      const bandColumns = zoneColumnsFor(band.sections, band.group.columns);
      return (
        <GroupBand
          key={band.group.id}
          group={band.group}
          anchorId={anchorId}
          count={chipCounts.get(band.group.id) ?? null}
          hidden={isBandHidden(band)}
          collapsed={band.sections.filter((section) => !hiddenIds.has(section.id)).length === 1}
        >
          {bandColumns !== null
            ? renderZoneRows(band.sections, bandColumns)
            : band.sections.map((section) => renderSection(section, { className: sectionGap }))}
        </GroupBand>
      );
    },
    [chipCounts, hiddenIds, isBandHidden, renderSection, renderZoneRows, sectionGap, zoneColumnsFor]
  );

  // The page-level grid exists only for a groupless view; a grouped view's stray sections
  // (a dangling group id) stay a plain list.
  const pageColumns = grouped ? null : zoneColumnsFor(ungrouped, columns);
  const isEmpty = isContentRegionEmpty(partition);

  return (
    <BandCountContext.Provider value={echoedCounts}>
      <div className={clsx('flex min-w-0 flex-col', className)}>
        {showBar ? (
          <JumpBar
            bands={liveBands}
            counts={chipCounts}
            activeGroupId={activeGroupId}
            onActivate={onActivate}
          />
        ) : null}
        <div
          ref={contentRegionRef}
          data-testid="entity-view-content-region"
          data-arrangement={arrangement}
          className={clsx('min-w-0', isStacked ? undefined : 'px-[2px] pb-[24px] pt-[14px]')}
        >
          {isEmpty ? (
            <EmptyContentRegion />
          ) : (
            <>
              {/* Inert rail placements in a stacked view: leading, never dropped. */}
              {leading.map((section) => renderSection(section, { className: sectionGap }))}
              {bands.map((band) => renderBand(band))}
              {/* Trailing flow: placement-less and dangling-group sections. A
                groupless stacked view puts them in ONE page-level zone grid. */}
              {ungrouped.length > 0
                ? pageColumns !== null
                  ? renderZoneRows(ungrouped, pageColumns)
                  : ungrouped.map((section) => renderSection(section, { className: sectionGap }))
                : null}
            </>
          )}
        </div>
      </div>
    </BandCountContext.Provider>
  );
}
