/**
 * `PageHeaderRow` — back chevron · breadcrumb · per-type identity chip · actions,
 * right-aligned. Rendered above BOTH arrangements (DESIGN → Layout & Spacing:
 * "under a page-header row (back · breadcrumb · type chip · actions, pad 10×18)").
 *
 * ## It is a SIBLING of the content region, never a child
 *
 * `observeContentRegionLcp` attributes LCP by DOM containment, and the LCP target is
 * specifically the *content* region. A header inside that element would let header
 * text — or worse, the stacked header's photo — win the region's LCP and quietly
 * make the metric measure the wrong thing. The jump bar is the precedent
 * this copies; `__tests__/header.test.tsx` asserts the non-containment negatively in
 * both arrangements, because this is the invariant most likely to break silently.
 *
 * ## The `'header'` region's first call site
 *
 * `ViewRegion` has declared `'header'` from the start with nothing calling it (the rail
 * wired `'identity-rail'`; this is the last of the three). `markRegionStart` during
 * render, `markRegionComplete` in an effect keyed on the entity — the same shape as
 * the other two, using the existing functions. No new telemetry is introduced.
 *
 * ## Back
 *
 * A plain button on `window.history.back()`, not a router hook. "Back" means
 * browser-history back — there is no fixed destination that is correct from every
 * entry path (list, search, an asset's Entities tab, a deep link) — and TanStack
 * Router's browser history listens for the resulting `popstate`, so the router state
 * follows. It also keeps this component renderable without a `RouterProvider`, which
 * the breadcrumb's `Link` genuinely needs and the whole row otherwise would not.
 */

import { useEffect } from 'react';
import { ChevronLeft } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import type { ContextSummary } from '../api';
import { useEntityTypes } from '../api';
import type { Entity } from '../types';
import { EntityBreadcrumb } from './EntityBreadcrumb';
import { HeaderActions } from './HeaderActions';
import { isBreadcrumbEnabled } from './headerBindings';
import { EntityTypeChip } from './identity';
import { markRegionComplete, markRegionStart, type ViewTelemetryContext } from './telemetry';
import type { ViewActionSlot, ViewDefinitionBody } from './types';
import { useHeaderModel } from './useHeaderModel';

interface PageHeaderRowProps {
  entityId: string;
  entity?: Entity;
  summary?: ContextSummary;
  body: ViewDefinitionBody | null | undefined;
  telemetry: ViewTelemetryContext;
  /** Workflow-launch seam, threaded to the actions cluster. */
  onLaunchWorkflow?: (action: ViewActionSlot) => void;
  /** Graph-modal seam, threaded to the actions cluster. */
  onExploreGraph?: () => void;
}

export function PageHeaderRow({
  entityId,
  entity,
  summary,
  body,
  telemetry,
  onLaunchWorkflow,
  onExploreGraph,
}: PageHeaderRowProps) {
  const { t } = useI18n('entities');
  const model = useHeaderModel(entity, summary, body);
  // The SAME shared, 5-minute-cached catalog the identity chip already resolved through —
  // a second observer, not a second request.
  const { data: entityTypes } = useEntityTypes();
  const ontologyRefs =
    entityTypes?.find((option) => option.id.trim().toLowerCase() === model.identity.slug)
      ?.ontologyRefs ?? [];

  markRegionStart('header', telemetry);
  useEffect(() => {
    markRegionComplete('header', telemetry);
    // One measure per page open, not per context-object identity change — the
    // same guard `IdentityRail` and the content region use.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [entityId]);

  return (
    <div
      data-testid="entity-view-page-header"
      // the design system's 10×18.
      className="flex min-w-0 items-center gap-3 px-[18px] py-[10px]"
    >
      {/*
        The RAC `Button` primitive at `variant="unstyled"` — the variant documented
        for "fully custom pressable elements … without the button chrome". It brings
        the press/aria wiring and the shared focus ring; the chevron's own 24px box
        and hover treatment stay local, because none of `Button`'s sizes is a bare
        icon at this scale.
      */}
      <Button
        variant="unstyled"
        onPress={() => window.history.back()}
        aria-label={t('VIEW_RENDERER.BACK')}
        data-testid="entity-view-back"
        className="inline-flex shrink-0 items-center rounded-md p-1 text-text-secondary transition-colors hover:text-text"
      >
        <ChevronLeft aria-hidden="true" className="size-4" />
      </Button>

      {isBreadcrumbEnabled(body?.header) ? (
        <EntityBreadcrumb
          summary={summary}
          currentTitle={model.title}
          currentEntityTypeId={model.identity.slug || null}
          entityId={entityId}
        />
      ) : null}

      <EntityTypeChip identity={model.identity} data-testid="entity-view-type-chip" />

      {/*
        The type's ontology terms (`omc:NarrativeLocation`) — informational interop
        annotations read by no runtime rule, so they are
        small, mono and quiet beside the identity chip, and absent for a type that
        declares none. Hidden on the narrowest container, where the chip row is already
        full and the terms are the first thing a reader can do without.
      */}
      {ontologyRefs.length > 0 ? (
        <span
          role="group"
          aria-label={t('VIEW_RENDERER.ONTOLOGY_REFS_LABEL')}
          data-testid="entity-view-ontology-refs"
          className="hidden min-w-0 items-center gap-1 @min-[640px]:inline-flex"
        >
          {ontologyRefs.map((ref) => (
            <span
              key={ref}
              title={t('VIEW_RENDERER.ONTOLOGY_REF_TITLE', { ref })}
              data-testid={`entity-view-ontology-ref-${ref}`}
              className="truncate rounded-md border border-[var(--surface-border)] bg-[var(--surface-bg)] px-1.5 py-0.5 font-mono text-micro-1 text-ev-micro-muted"
            >
              {ref}
            </span>
          ))}
        </span>
      ) : null}

      {/* Pushes the cluster right without a justify-between that would also
          separate the back chevron from the breadcrumb. */}
      <div className="flex-1" />

      <HeaderActions
        entityId={entityId}
        body={body}
        summary={summary}
        onLaunchWorkflow={onLaunchWorkflow}
        onExploreGraph={onExploreGraph}
      />
    </div>
  );
}
