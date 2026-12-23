/**
 * The page composition: a definition body plus one entity, arranged.
 *
 * ## Why this is its own component
 *
 * `EntityViewRoute` used to hold both jobs — decide WHICH definition to render (resolve
 * the ladder, reconcile a version echo, fall back to the legacy screen) and then render
 * it. The view builder needs the second job with a different answer to the first: the view
 * builder's preview renders the author's **draft**, or the currently published version,
 * neither of which the resolve ladder will ever hand back.
 *
 * Reproducing the arrangement inside the builder was the alternative, and it is the one
 * this file exists to refuse. A second copy of "header above, rail beside, content
 * region inside, in this nesting" is a copy that drifts — and it would drift silently,
 * because the whole promise of the preview is that it matches. So the composition is one
 * component with the body as an argument, and both callers get the same tree.
 *
 * ## What is NOT here
 *
 * The page-level SURFACES — version history, the asset picker, the link dialog, the
 * graph modal — stay with `EntityViewRoute`. They are write affordances plus one modal,
 * each with its own mounted-only-while-open discipline and its own reasons (see that
 * file's comments about LCP attribution and page-open reads). A preview supplies its own
 * openers through `ViewSurfaceProvider`, which is exactly the seam that context exists
 * to be.
 *
 * The fallback decision is not here either. "No definition resolved" is a question about
 * resolution, and the answer (the retained legacy screen) is a different page, not a
 * different composition.
 *
 * ## The header is a SIBLING of the content region, and that is load-bearing
 *
 * `observeContentRegionLcp` attributes by DOM containment and the LCP target is the
 * content region, so header text — or the stacked header's 190px photo — nested inside it
 * would silently make the metric measure the wrong element. Both arrangements therefore
 * put their header above the region, never within. The jump bar set the
 * precedent; this component is now the single place that can get it wrong.
 */

import { useRef, type RefObject } from 'react';
import { clsx } from 'clsx';
import type { Entity } from '../types';
import { PAGE_CONTAINER_CLASS, layoutVarsStyle } from './anchors';
import { partitionWithout, type LayoutPartition } from './layout';
import { ContentRegion } from './ContentRegion';
import { IdentityRail } from './IdentityRail';
import { IdentityPanelEntry } from './IdentityPanelEntry';
import { LinkBusProvider } from './linking/LinkBusContext';
import { PageHeaderRow } from './PageHeaderRow';
import { SectionVisibilityProvider } from './SectionVisibilityContext';
import { relationshipProfileOf } from './relationships/relationshipSectionModel';
import { StackedHeader } from './StackedHeader';
import type { ViewTelemetryContext } from './telemetry';
import type { ContextSummary } from '../api';
import type { ViewDefinitionBody } from './types';
import type { ViewCompositionShape } from './compositionShape';

export interface ViewCompositionProps extends ViewCompositionShape {
  /** The definition being drawn. The header reads it directly for its bindings. */
  body: ViewDefinitionBody | null | undefined;
  entityId: string;
  entity?: Entity;
  summary?: ContextSummary;
  telemetry: ViewTelemetryContext;
  /** The reader's page passes its LCP-observed region ref; a preview passes nothing. */
  contentRegionRef?: RefObject<HTMLDivElement | null> | undefined;
  /** Extra classes on the page root — a preview frame uses it for its own sizing. */
  className?: string;
  /**
   * How much fixed chrome sits above this surface, in px. Defaults to the reader's app
   * chrome; the view builder's preview scrolls its own container under none and passes 0.
   *
   * Four offsets read it — the sticky rail's `top`, the rail's `100vh - chrome` ceiling,
   * the anchor scroll margin (all three via the `--ev-top-chrome-h` property published
   * here) and the scrollspy's top inset (threaded, because an `IntersectionObserver`
   * `rootMargin` cannot be a `var()`). See `layoutVarsStyle` and `scrollSpyRootMargin`.
   */
  topChromePx?: number;
  /**
   * The identity rail's height ceiling as a CSS length — the host's own SCROLLPORT height.
   * Defaults to the reader's `100vh - chrome`. See `RAIL_MAX_HEIGHT_VAR`.
   */
  railMaxHeight?: string;
  /**
   * Why the identity image's "change key art" affordance is unavailable, when it is.
   *
   * The preview passes a reason: the CTA is drawn (a reader with the grant sees it) and
   * disabled with an explanation, which misrepresents nothing, fabricates no permission map
   * and needs no flag on the frozen component contract. `IdentityRail` already took this
   * prop — it was the mitigation this surface had been missing.
   */
  changeKeyArtDisabledReason?: string;
  /** Test handle. Defaults to the reader's, so existing assertions keep working. */
  /**
   * Draw sections that report themselves empty instead of hiding them (`hideWhenEmpty`).
   * The view builder's preview sets it: an author has to be able to select a section that
   * currently has nothing to show.
   */
  drawEmptySections?: boolean;
  testId?: string;
}

export function ViewComposition({
  body,
  sections,
  arrangement,
  partition,
  entityId,
  entity,
  summary,
  telemetry,
  contentRegionRef,
  className,
  topChromePx,
  railMaxHeight,
  changeKeyArtDisabledReason,
  drawEmptySections = false,
  testId = 'entity-view-renderer',
}: ViewCompositionProps) {
  /*
    The region always carries a ref; only the READER's ref is observed. A preview has no
    LCP to attribute — the LCP target is about what a consumer waits for, and nobody is waiting on
    a rehearsal — so it passes none and gets this one. Making `ContentRegion`'s prop
    optional was the alternative and it is worse: the ref is what `scrollIntoView` and the
    focus handoff use, so "no ref" is not a state that component should have to hold.
  */
  const ownRef = useRef<HTMLDivElement | null>(null);
  const region = (regionClassName?: string, regionPartition: LayoutPartition = partition) => (
    <ContentRegion
      partition={regionPartition}
      arrangement={arrangement}
      entityId={entityId}
      entity={entity}
      summary={summary}
      telemetry={telemetry}
      contentRegionRef={contentRegionRef ?? ownRef}
      className={regionClassName}
      topChromePx={topChromePx}
      columns={body?.columns}
    />
  );

  // The stacked arrangement renders the location map in its header as a full
  // interactive map, so the same `map` section must not also render in the content
  // region below (a second live basemap for one coordinate). Filtered for the stacked
  // content region only — the shared partition and the rail arrangement keep theirs.
  //
  // Only a map WITHOUT a relationship source is that duplicate: the header plots the
  // page entity's own point, and a map reading a relationship draws the places the
  // header never shows, so it stays in the region.
  const stackedRegionPartition =
    arrangement === 'rail'
      ? partition
      : partitionWithout(
          partition,
          (section) => section.component === 'map' && relationshipProfileOf(section) === null
        );

  return (
    /*
      ONE link bus per page, scoped to the entity: sections bound to the same
      relationship and direction share hover, period brushing and map panning through it,
      and navigating to another entity starts a fresh one. Here rather than in the route so
      the view builder's preview — which renders this same composition — links exactly as
      the reader does.
    */
    <SectionVisibilityProvider
      defaults={body?.sectionDefaults}
      drawEmptySections={drawEmptySections}
    >
      <LinkBusProvider scope={entityId}>
        {/*
        No `max-w-5xl`. The original shell capped the page at 1024px, which would squeeze the
        `rail` arrangement's 300px column into a narrow strip; DESIGN gives that arrangement
        a `flex-1` content region and the `stacked` arrangement no max width at all.

        `--ev-jump-bar-h` and `--ev-top-chrome-h` are declared HERE rather than on the bar:
        rail section headings are anchors too, the rail's bounded height reads the
        top-chrome property, and neither is inside the bar's subtree.

        `@container` makes every layout breakpoint below measure THIS element rather than
        the browser window — see `PAGE_CONTAINER_CLASS`.
      */}
        <div
          className={clsx('w-full', PAGE_CONTAINER_CLASS, className)}
          data-testid={testId}
          data-arrangement={arrangement}
          style={layoutVarsStyle(topChromePx, railMaxHeight)}
        >
          {/* A SIBLING of the content region, never a child — see the module doc. */}
          <PageHeaderRow
            entityId={entityId}
            entity={entity}
            summary={summary}
            body={body}
            telemetry={telemetry}
          />
          {arrangement === 'rail' ? (
            <div className="flex flex-col gap-[18px] px-[18px] py-[14px] @min-[1024px]:flex-row">
              {/* UNCONDITIONAL: the column always carries the identity
              content (key art, h1, composite subtitle, status chips), so "no
              rail-placed sections" no longer means "no rail". */}
              <IdentityRail
                sections={partition.rail}
                entityId={entityId}
                entity={entity}
                summary={summary}
                telemetry={telemetry}
                body={body}
                changeDisabledReason={changeKeyArtDisabledReason}
              />
              {region('flex-1')}
            </div>
          ) : (
            <div className="px-5 pb-[26px] pt-4">
              {/* Also a SIBLING of the content region — see the module doc. The 190px photo
              in here is precisely the element that would win the content region's LCP if
              it were nested inside it. */}
              <StackedHeader
                entityId={entityId}
                entity={entity}
                summary={summary}
                body={body}
                sections={sections}
              />
              {region(undefined, stackedRegionPartition)}
              {/*
                The identity entry row, for the arrangement that has no rail to put it in. After
                the content region rather than inside it: the region holds content-region
                SECTIONS and nothing else attributes its LCP, and this is not a section.
              */}
              <IdentityPanelEntry entity={entity} summary={summary} className="mt-4" />
            </div>
          )}
        </div>
      </LinkBusProvider>
    </SectionVisibilityProvider>
  );
}
