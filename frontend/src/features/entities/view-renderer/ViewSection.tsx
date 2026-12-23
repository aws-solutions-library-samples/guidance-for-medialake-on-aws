/**
 * ViewSection — one section frame.
 *
 * Named `ViewSection`, not `EntitySection`: `components/EntitySection.tsx`
 * already exists and is the entity LIST page's type group. Different thing,
 * different layer.
 *
 * The frame is the blast-radius boundary. Everything inside one
 * section is contained:
 *
 * - its own `FeatureErrorBoundary`, feature string
 *   `EntityView:{component}:{section.id}` so the logged context names the exact
 *   failing section rather than "the entity page";
 * - `QueryErrorResetBoundary` around it (the repo's canonical pairing), so the
 *   fallback's retry also resets the section's failed queries;
 * - `FeatureErrorFallback` as the fallback — the compact inline degraded state.
 *   The boundary's default full glass card is far too heavy to repeat per
 *   section on a page that may carry a dozen.
 *
 * A section that throws degrades to that inline state; its siblings and the page
 * render on. A section whose `component` is not in the registry renders the
 * designed degraded state — not blank, not an error.
 *
 * ## The section-placement action toolbar lives HERE
 *
 * The UX contract puts a `section` action slot "in the header cluster", and the section's
 * header cluster is this frame's `<h2>` row — the frame owns the heading, so it owns the
 * cluster beside it. Putting it here rather than in each component's own chrome means every
 * one of the twelve components gets section actions from one edit, and there is exactly one
 * definition of what a section toolbar looks like. `AssetSectionChrome` and
 * `RelationshipChrome` were the rejected homes: they are per-family, so the toolbar would
 * have had two implementations and eight components would have had none.
 *
 * It is rendered OUTSIDE the error boundary, deliberately. A section whose query throws
 * still has a valid heading and a valid author-placed action; putting the toolbar inside
 * would make a failed fetch also remove an affordance that has nothing to do with the fetch.
 *
 * `WorkflowActionsMenu` renders `null` when the server offered nothing, so an unbound
 * section's heading row is byte-identical to what it was before this story — the AC's
 * "empty slots render nothing", with no empty toolbar and no layout shift.
 */

import { useEffect } from 'react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { FeatureErrorBoundary, FeatureErrorFallback } from '@/shared/components/errors';
import { Button } from '@/shared/components/ui/primitives';
import type { Entity } from '../types';
import type { ContextSummary, ContextSummaryActionSlot } from '../api';
import { slotsForSection } from './actionSlots';
import { anchorScrollStyle, sectionAnchorId } from './anchors';
import { resolveComponent } from './registry';
import { sectionHeading } from './sectionHeading';
import { markSectionComplete, markSectionStart, type ViewTelemetryContext } from './telemetry';
import type { ViewSectionDefinition } from './types';
import { useHiddenSectionIds } from './SectionVisibilityContext';
import { useViewSurface } from './ViewSurfaceContext';
import { WorkflowActionsMenu } from './WorkflowActionsMenu';

interface ViewSectionProps {
  section: ViewSectionDefinition;
  entityId: string;
  entity?: Entity;
  summary?: ContextSummary;
  /** Resolution identity for this render, threaded into section timings. */
  telemetry: ViewTelemetryContext;
  /**
   * Anchor id to put on the heading instead of the section's own.
   *
   * Set for a **single-section group**, whose group header collapses into this
   * section's heading — so the group's jump chip scrolls to, and focuses, this
   * `<h2>` rather than a separate band element.
   */
  anchorId?: string;
}

/**
 * A section's fetch-failure state — the surface a per-section timeout lands on.
 *
 * A query error is not a thrown error, so it never reaches the error boundary:
 * the section renders this instead, with a retry that re-runs only that
 * section's query. The page is never involved.
 *
 * **No production call site at first** — the registry shipped stubs, which
 * fetch nothing. The data-driven sections wire it as they add the real data-driven
 * sections; the timeout path is pinned against it today.
 */
export function SectionErrorState({ onRetry }: { onRetry?: () => void }) {
  const { t } = useI18n(['entities', 'common']);
  return (
    <div
      className="rounded-lg bg-status-error-bg p-4 text-status-error-text"
      data-testid="section-error"
      role="alert"
    >
      <p className="text-sm">{t('VIEW_RENDERER.SECTION_LOAD_FAILED')}</p>
      {onRetry ? (
        <Button variant="ghost" onPress={onRetry}>
          {t('common:ACTIONS.RETRY')}
        </Button>
      ) : null}
    </div>
  );
}

export function ViewSection({
  section,
  entityId,
  entity,
  summary,
  telemetry,
  anchorId,
}: ViewSectionProps) {
  const { t } = useI18n('entities');
  const { launchWorkflow } = useViewSurface();
  const Component = resolveComponent(section.component);
  // Taken off the page by `hideWhenEmpty` but kept mounted, so it can come back (see
  // `SectionVisibilityContext`). The lazy wrapper hides its own box for the content region;
  // this covers the rail, which renders sections without one.
  const hidden = useHiddenSectionIds().has(section.id);
  // A section that ships without a label reads its default heading (`sectionHeading`).
  const label = sectionHeading(section, t, t('VIEW_RENDERER.UNTITLED_SECTION'));

  // Section-placement slots this section owns. Already the server's effective set.
  const sectionSlots = slotsForSection(summary, 'section', section.id);
  const launchSectionAction = (slot: ContextSummaryActionSlot) => {
    // Rule: section = entity. The section is CONTEXT (it rides along as `sectionId`, taken
    // from the slot), not a target — there is no single row to name.
    launchWorkflow(slot, { placement: 'section' });
  };

  // Per-section timing. Mounted-to-painted for THIS section only; the mark
  // is written before the effect so the measure spans the render, and every
  // timing call is jsdom-guarded inside the telemetry module.
  markSectionStart(section.id, telemetry);
  useEffect(() => {
    markSectionComplete(section.id, section.component, telemetry);
    // The section identity is what matters; re-measuring on every context object
    // identity change would emit duplicate timings for the same paint.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [section.id, section.component, entityId]);

  return (
    <section
      className={clsx(
        // `relative` is load-bearing, not decoration: the metadata card's two
        // corner pills position against this bordered box so they straddle its
        // edge. The surface classes happen to set it too; stating it here keeps
        // the anchor if those ever change.
        'relative surface-backdrop surface-noise space-y-2 rounded-xl border p-4',
        'bg-[var(--surface-bg)] border-[var(--surface-border)]'
      )}
      hidden={hidden}
      data-testid={`view-section-${section.id}`}
      data-section-component={section.component}
      aria-label={label}
    >
      {/*
        EXPERIENCE → Accessibility floor: EVERY section heading is focusable
        (`tabindex="-1"`) and carries `scroll-margin-top`, not just group headers —
        so screen-reader users can navigate heading-to-heading and land clear of the
        sticky jump bar. `anchorId` overrides the id for a single-section group,
        whose band collapses into this heading.
      */}
      <div className="flex items-start justify-between gap-2">
        <h2
          id={anchorId ?? sectionAnchorId(section.id)}
          tabIndex={-1}
          style={anchorScrollStyle()}
          className="text-sm font-semibold text-text"
        >
          {label}
        </h2>
        <WorkflowActionsMenu
          slots={sectionSlots}
          onLaunch={launchSectionAction}
          testId={`section-action-run-workflow-${section.id}`}
        />
      </div>
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary
            feature={`EntityView:${section.component}:${section.id}`}
            onReset={reset}
            fallback={<FeatureErrorFallback feature={label} />}
          >
            <Component section={section} entityId={entityId} entity={entity} summary={summary} />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </section>
  );
}
