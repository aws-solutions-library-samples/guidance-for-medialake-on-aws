/**
 * IdentityRail — the `rail` arrangement's fixed 300px left column ("Arrangement A").
 *
 * ## What it is, and what it deliberately is not
 *
 * DESIGN: "fixed 300px left column — page content, NOT a SidePanel dock. No
 * collapse handle, no resize." So there is no dock, no resizer and no collapse
 * affordance here, by instruction.
 *
 * The column is **unconditional**: it always carries the identity
 * content (key art, `h1`, composite subtitle, status chips), so "no rail-placed
 * sections" no longer means "no rail". Only the `stacked` arrangement has no rail at
 * all, and that decision lives in `EntityViewRoute`.
 *
 * It is **not a second page-level scroller**. The mock's model
 * (`.page{overflow:hidden}` + `.idrail{overflow-y:auto}`) presumes the window
 * scrolls; this app scrolls an inner `<main>` element (`AppScrollContext`), and
 * replacing that with a page-level double scrollbar would break every consumer
 * that targets it. The rail is `sticky` instead, which gives the same "pinned for
 * the life of the page scroll" behaviour with one page scroller.
 *
 * It *is* height-bounded with its own inner scroller, which is a different thing.
 * A `sticky` box taller than the scrollport pins at its `top` and never unsticks,
 * so anything below the fold inside it is permanently unreachable — and this column
 * carries key art, title, subtitle and status chips to this same 300px column, which
 * makes overflow the expected case rather than a corner. So above `lg` the column
 * is capped at `100vh` minus the top chrome and scrolls internally. Below `lg` it
 * is an ordinary full-width block in the page flow, where a cap would create a
 * pointless tiny scroller — hence the 1024px container gate on both.
 *
 * `sticky` needs an explicit top offset, not `top-0`: `<main>` scrolls, but its
 * padding box still starts at y=0, inside `TopBar`'s fixed 9…79px band. See
 * `anchors.ts` for the derivation; `stickyTopStyle()` is the one place it is
 * stated.
 *
 * ## Responsive is pure CSS
 *
 * Below `lg` (1024px) the rail folds into a stacked identity block ABOVE the
 * content. That is the parent's `flex-col @min-[1024px]:flex-row` plus the 300px width here —
 * no JS, no `matchMedia`, no layout state.
 *
 * ## Rail sections are not lazy
 *
 * EXPERIENCE → State patterns: "Identity rail/header + jump bar render first". The
 * rail is above the fold by definition, so its sections render eagerly and never
 * pay for an observer.
 */

import { useEffect } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { stickyTopStyle } from './anchors';
import { useEntityKeyArt, type ContextSummary } from '../api';
import { DEFAULT_ART_SLOT } from '@/shared/imaging/art-bake';
import type { Entity } from '../types';
import { HeaderBadges } from './HeaderBadges';
import { InterviewTiming, InterviewTitleLink } from './InterviewTiming';
import { interviewSpanOf } from '../model/interviewSpan';
import { EntityProvenance } from './EntityProvenance';
import { EntityWebSources } from './EntityWebSources';
import { KeyArt } from './KeyArt';
import { markRegionComplete, markRegionStart, type ViewTelemetryContext } from './telemetry';
import { IdentityGovernancePanels } from './IdentityGovernancePanels';
import { ViewSection } from './ViewSection';
import { useViewSurface } from './ViewSurfaceContext';
import type { KeyArtWriteTarget } from './metadata/metadataSectionModel';
import type { ViewDefinitionBody, ViewSectionDefinition } from './types';
import { keyArtDisabledMessage, useHeaderModel } from './useHeaderModel';
import { useCuedPosterResolver } from '../model/cuedPoster';
import { readAnalysisStatus, readInterviewParts } from '../model/analysisStatus';

interface IdentityRailProps {
  /** Sections whose placement is `{rail: true}`, in definition order. */
  sections: readonly ViewSectionDefinition[];
  entityId: string;
  entity?: Entity;
  summary?: ContextSummary;
  telemetry: ViewTelemetryContext;
  /** The resolved definition body — the rail's identity content reads its header. */
  body?: ViewDefinitionBody | null;
  /**
   * A SURFACE-level reason the "change key art" chip cannot act, for a host that is not
   * the reader's page — the view builder's preview passes one.
   *
   * It is a fallback, not an override: an eligibility problem the model already found
   * (no key-art field, or no write grant on that namespace) is the reason a *reader*
   * would be shown, and a preview that replaced it would misreport the page it is
   * rehearsing. So the model's reason wins and this one fills the otherwise-enabled
   * case, which is the only case a preview needs to close.
   */
  changeDisabledReason?: string;
}

export function IdentityRail({
  sections,
  entityId,
  entity,
  summary,
  telemetry,
  body,
  changeDisabledReason,
}: IdentityRailProps) {
  const { t } = useI18n('entities');
  const model = useHeaderModel(entity, summary, body);
  // One art, so one filmstrip read — and none at all unless the art carries a cue.
  const cuedPosterFor = useCuedPosterResolver([model.art]);
  // The provenance half of the art. Only fetched when the header actually shows
  // art — a monogram has no credit to display, so there is nothing to ask for.
  const keyArt = useEntityKeyArt(entityId, { enabled: Boolean(model.thumbnail) });
  const keyArtBlocked = keyArtDisabledMessage(model);
  const resolvedChangeDisabledReason = keyArtBlocked
    ? t(keyArtBlocked.key, keyArtBlocked.vars)
    : (changeDisabledReason ?? null);
  // `onChangeKeyArt` prop is gone: the asset picker is a PAGE-LEVEL
  // panel, and `ViewSurfaceContext` is where page-level surfaces live
  // now — so the rail asks for it rather than being handed a callback through the
  // route. Outside a provider the surface is inert, which is what a unit render of
  // this component wants.
  const surface = useViewSurface();

  // The `identity-rail` region has been declared in `ViewRegion` from the start
  // with nothing calling it. This is its call site, mirroring the content-region
  // pattern exactly: start during render, complete in an effect.
  markRegionStart('identity-rail', telemetry);
  useEffect(() => {
    markRegionComplete('identity-rail', telemetry);
    // One measure per page open, not per context-object identity change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [entityId]);

  return (
    <aside
      data-testid="entity-view-identity-rail"
      // `@min-[1024px]:max-h-…` reads `--ev-top-chrome-h` rather than the TS constant:
      // it has to be a breakpoint-gated Tailwind arbitrary value, and a class cannot
      // interpolate a constant. The custom property is published from that same
      // constant on the renderer root (`layoutVarsStyle()`).
      //
      // CONTAINER queries, not viewport ones — see `PAGE_CONTAINER_CLASS`. The 1024px
      // threshold is unchanged; what changed is which width it measures. `100vh` stays
      // viewport-relative on purpose: the rail's scroll ceiling is about the reader's
      // screen, not the page's column.
      className={clsx(
        'w-full space-y-4 @min-[1024px]:sticky @min-[1024px]:w-[300px]',
        '@min-[1024px]:shrink-0 @min-[1024px]:self-start',
        'scrollbar-thin @min-[1024px]:max-h-[var(--ev-rail-max-h)]',
        '@min-[1024px]:overflow-y-auto'
      )}
      style={stickyTopStyle()}
    >
      {/*
        The identity content, ABOVE the rail sections (DESIGN → Identity rail:
        "key art (16/10 landscape; 4:5 portrait on Person), title + subtitle,
        status chips, metadata mcard(s)"). This is what the bounded internal
        scroller exists for — the column now overflows in the normal case.

        Not a section: it is never placed, never grouped, never in the scrollspy.
      */}
      <div data-testid="entity-view-rail-identity" className="space-y-3">
        <KeyArt
          src={model.thumbnail ?? model.faceArt}
          monogram={model.monogram}
          slug={model.identity.slug}
          title={model.title}
          // A playable primary asset makes the rail's key art a poster + pooled
          // inline player (the card rule, resolved once in useHeaderModel).
          art={model.art}
          // The frame at the interview's in point, so the header still and the playhead
          // agree before anything is armed.
          cuedPosterUrl={cuedPosterFor(model.art)}
          // Credit for a licensed image. Fetched separately from the entity so the
          // detail read stays lean; a failed provenance read degrades to "no credit
          // shown" rather than breaking the header.
          attribution={keyArt.data?.slots?.[DEFAULT_ART_SLOT]?.attribution}
          aspectClass={model.aspectClass}
          canChange={model.canChangeKeyArt}
          // Two eligibility problems, both disabled-with-reason rather than a
          // picker whose selection would be discarded or 403'd:
          // the type names no key-art field / no schema to put it in, or the
          // caller holds no write grant on that namespace — which is the gate the
          // WRITE is actually enforced by.
          //
          // A host surface can add a third: see `changeDisabledReason`.
          changeDisabledReason={resolvedChangeDisabledReason}
          // ONE concern each, deliberately. A REASON is what disables the chip — `KeyArt`
          // does that itself, from this very prop — and the handler answers a different
          // question: is there a write target to open a picker against at all. ORing the two
          // here disabled the chip twice, which reads as belt-and-braces and is really just
          // a second place for them to disagree.
          onChangeKeyArt={
            model.keyArtTarget === null
              ? undefined
              : () => surface.openAssetPicker(model.keyArtTarget as KeyArtWriteTarget)
          }
          data-testid="entity-view-rail-key-art"
        />
        <div className="space-y-1 px-[2px]">
          {/*
            The page's `h1`. Section headings are `h2`, so the outline
            is h1 → h2 with no gap; the stacked header owns the `h1` in the other
            arrangement, and exactly one of the two renders per page.

            Plain text children: the title can come from author-entered metadata,
            so it is escaped at the component boundary.
          */}
          <h1
            data-testid="entity-view-title"
            className="text-[17px] font-extrabold leading-[1.25] text-text"
          >
            {/* An interview's title opens its programme at the interview's start. */}
            <InterviewTitleLink entity={entity}>{model.title}</InterviewTitleLink>
          </h1>
          {/* `null` subtitle renders NO element — not an empty one. */}
          {model.subtitle !== null ? (
            <p data-testid="entity-view-subtitle" className="text-[11.5px] text-text-secondary">
              {model.subtitle}
            </p>
          ) : null}
        </div>
        <HeaderBadges
          boundBadges={model.boundBadges}
          stateChips={model.stateChips}
          identity={entity}
          analysisStatus={readAnalysisStatus(entity)}
          // The timing row below shows the parts as links; not twice.
          interviewParts={entity && interviewSpanOf(entity) ? null : readInterviewParts(entity)}
          className="px-[2px]"
          data-testid="entity-view-rail-badges"
        />
        <InterviewTiming
          entity={entity}
          className="px-[2px]"
          data-testid="entity-view-rail-interview-timing"
        />
        <EntityProvenance
          provenance={entity?.provenance}
          className="px-[2px]"
          data-testid="entity-view-rail-provenance"
        />
        <EntityWebSources
          metadata={entity?.metadata}
          entityId={entityId}
          className="px-[2px]"
          data-testid="entity-view-rail-web-sources"
        />
      </div>
      {sections.map((section) => (
        <ViewSection
          key={section.id}
          section={section}
          entityId={entityId}
          entity={entity}
          summary={summary}
          telemetry={telemetry}
        />
      ))}
      {/*
        The persona-identity governance panels, below the placed sections rather than among
        them — they are not sections and never enter the scrollspy. `IdentityGovernancePanels`
        owns the person gate and the reasoning; the stacked arrangement mounts the same
        component, which is what keeps the two arrangements from disagreeing about whether a
        person's stored faces are visible.
      */}
      <IdentityGovernancePanels entityId={entityId} entity={entity} summary={summary} />
    </aside>
  );
}
