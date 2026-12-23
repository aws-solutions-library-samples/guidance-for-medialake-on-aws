/**
 * LazySection — a content-region section, mounted on approach.
 *
 * ## The first {@link EAGER_SECTION_COUNT} sections are NOT gated
 *
 * An `IntersectionObserver` callback is asynchronous by contract: it cannot fire
 * before the first paint. Gating the above-the-fold sections on it would therefore
 * guarantee a skeleton flash *in the LCP element itself* — which is exactly the
 * thing the LCP target measures. So the first two content-region sections in document order
 * render eagerly and the gate starts at the third.
 *
 * ## Jump-to-unloaded
 *
 * EXPERIENCE: "a jump-chip click to an unloaded section scrolls immediately and
 * loads it on arrival". `revealed` is that path — `ContentRegion` sets it
 * imperatively in the same handler that scrolls, bypassing the observer entirely.
 * The scroll runs against the pre-mount DOM (the skeleton's reserved height), so it
 * is immediate; the section mounts underneath it.
 *
 * ## Every deferred section is ANCHOR-ADDRESSABLE while it is a skeleton
 *
 * The skeleton carries `anchorId ?? sectionAnchorId(section.id)` — byte-identical to
 * `ViewSection`'s `<h2>` — so `document.getElementById(sectionAnchorId(id))` resolves
 * for a section that has not mounted yet. That is what makes "scrolls immediately,
 * loads on arrival" work for a caller OUTSIDE the content region too: the stacked
 * header's minimap scrolls against the skeleton and the observer mounts the map
 * section on arrival. Without it, only a single-section group had an id (`anchorId`
 * is populated for nothing else) and every other pre-mount anchor lookup was a
 * silent no-op.
 *
 * ## The skeleton
 *
 * Height comes from the per-renderer table (`sectionSkeletons.ts`) so nothing
 * reflows above the arriving section. It follows the `Skeleton` primitive's
 * conventions — `aria-hidden`, `animate-pulse`, `bg-[var(--surface-bg)]` — and the
 * `CardGridSkeleton` precedent of mirroring the real layout's height.
 *
 * **Arrival is SILENT** (EXPERIENCE → Live-region policy: "lazy-loaded section
 * arrival is silent — scroll position carries context"). There is no `aria-live`
 * region, no status role and no announcement anywhere in this file, on purpose.
 *
 * ## Per-section isolation covers the SKELETON phase too
 *
 * The blast-radius guarantee is a `FeatureErrorBoundary` inside
 * `ViewSection`. That boundary is a *descendant* of this component, so while a
 * section is deferred it protects nothing: a throw out of `sectionSkeletonHeight`,
 * `sectionSkeletonSpec` or the anchor helpers would escape to the page and take
 * the whole view with it. The skeleton branch therefore carries its own boundary
 * (see {@link SectionSkeleton}), which restores the invariant across both phases
 * without moving `ViewSection`'s.
 *
 * ## Telemetry consequence, recorded rather than papered over
 *
 * `ViewSection` calls `markSectionStart` / `markSectionComplete` itself, so a
 * deferred section gets its marks at its DEFERRED mount. Its duration therefore
 * measures late-render-to-paint, not page-open-to-paint. That is the honest number
 * for a section that had not been asked for yet; pre-marking at page open would
 * fabricate a span that never happened.
 */

import { useEffect } from 'react';
import { clsx } from 'clsx';
import { FeatureErrorBoundary, FeatureErrorFallback } from '@/shared/components/errors';
import { Skeleton } from '@/shared/components/ui/primitives';
import type { Entity } from '../types';
import type { ContextSummary } from '../api';
import { anchorScrollStyle, sectionAnchorId } from './anchors';
import { sectionSkeletonHeight } from './sectionSkeletons';
import type { ViewTelemetryContext } from './telemetry';
import { useInView } from './useInView';
import { useHiddenSectionIds, useSectionFlags } from './SectionVisibilityContext';
import { ViewSection } from './ViewSection';
import type { ViewSectionDefinition } from './types';

/**
 * How many content-region sections render without waiting for the observer.
 *
 * Two, not one: the rail arrangement's content column and the stacked
 * arrangement's first zone row both routinely show two sections above the fold,
 * and the constant is about what is visible at first paint.
 */
export const EAGER_SECTION_COUNT = 2;

interface LazySectionProps {
  section: ViewSectionDefinition;
  entityId: string;
  entity?: Entity;
  summary?: ContextSummary;
  telemetry: ViewTelemetryContext;
  /** Set for a single-section group: the group's chip anchors to this section's heading. */
  anchorId?: string;
  /**
   * Accessible name for the stand-in anchor while the section is still a skeleton.
   *
   * Only meaningful alongside `anchorId`. A single-section group has no band label
   * — it collapsed into the section's heading — so the skeleton is the only thing
   * answering the chip's anchor, and it is otherwise an empty wrapper around an
   * `aria-hidden` placeholder.
   */
  anchorLabel?: string;
  /** Render immediately, no observer (above the fold). */
  eager?: boolean;
  /** Render immediately because a chip jumped here (bypasses the observer). */
  revealed?: boolean;
  /**
   * Fired once when a section that HOSTS a group anchor arrives after first paint,
   * so the scrollspy re-resolves that moving anchor. Deliberately not fired for
   * every deferred mount — see `ContentRegion`'s `settledAnchorIds`.
   */
  onSettled?: (sectionId: string) => void;
  className?: string;
}

/**
 * The deferred placeholder, isolated behind its own error boundary.
 *
 * Its own component rather than inline JSX because a boundary can only catch what
 * it *renders* — `sectionSkeletonHeight` has to run inside the boundary's subtree,
 * not in the parent that mounts it.
 */
function SectionSkeleton({
  section,
  summary,
  anchorId,
  anchorLabel,
  observerRef,
}: {
  section: ViewSectionDefinition;
  summary?: ContextSummary;
  anchorId?: string;
  anchorLabel?: string;
  observerRef: (node: HTMLDivElement | null) => void;
}) {
  const height = sectionSkeletonHeight(section, summary);

  return (
    <div
      ref={observerRef}
      // EVERY deferred section's anchor stays addressable, not just a single-section
      // group's. The id moves to the section's own heading when it mounts, and the
      // two never coexist because this element is replaced by that one — so this is
      // exactly `ViewSection`'s `<h2>` expression, kept identical on purpose.
      //
      // It used to be bare `anchorId`, which is populated ONLY for a single-section
      // group. Every other deferred section therefore had no anchor at page load,
      // and anything resolving one by id against the pre-mount DOM silently did
      // nothing: `StackedHeader`'s minimap click-through was a dead button whenever
      // the map sat past `EAGER_SECTION_COUNT`, which is the normal case for
      // the design system's location page.
      id={anchorId ?? sectionAnchorId(section.id)}
      // Matches the `<h2>` that replaces this element, so focusability does not
      // change across the swap. `-1` keeps it out of the tab order.
      tabIndex={-1}
      style={anchorScrollStyle()}
      data-testid={`view-section-skeleton-${section.id}`}
      data-section-component={section.component}
      data-skeleton-height={height}
      className={clsx(
        'surface-backdrop rounded-xl border p-4',
        'bg-[var(--surface-bg)] border-[var(--surface-border)]'
      )}
    >
      {/*
        The group's name, for the one anchor that would otherwise have none: the
        pulsing placeholder is `aria-hidden`, so without this the chip's target is
        an unnamed empty box. Visually hidden — DESIGN collapses this group's band,
        and arrival is silent, so nothing here may be seen or announced twice.
      */}
      {anchorId && anchorLabel ? <span className="sr-only">{anchorLabel}</span> : null}
      <Skeleton variant="rectangular" height={`${height}px`} />
    </div>
  );
}

export function LazySection({
  section,
  entityId,
  entity,
  summary,
  telemetry,
  anchorId,
  anchorLabel,
  eager = false,
  revealed = false,
  onSettled,
  className,
}: LazySectionProps) {
  // A section that may hide itself when empty is mounted at once: it can only learn it is
  // empty by reading, and a deferred one would sit as a skeleton until scrolled to.
  const { hideWhenEmpty } = useSectionFlags(section);
  const hidden = useHiddenSectionIds().has(section.id);
  const early = eager || hideWhenEmpty;
  const decided = early || revealed;
  const { ref, inView } = useInView<HTMLDivElement>({ enabled: !decided });
  const mounted = decided || inView;

  useEffect(() => {
    // A settle exists to tell the scrollspy that an anchor ELEMENT moved, and only
    // one class of anchor can move: a single-section group's, which lives on the
    // skeleton and then on the `<h2>`. `anchorId` is set for exactly that case.
    //
    // `eager` is excluded because such a section renders its `<h2>` on the first
    // pass — the anchor never moves, so a revision bump would only make the spy
    // tear down and rebuild (re-delivering initial entries) for nothing. Every
    // other deferred section is excluded for the same reason: its own anchor is
    // its own heading, which no chip points at.
    if (!mounted || early || anchorId === undefined) return;
    onSettled?.(section.id);
  }, [anchorId, early, mounted, onSettled, section.id]);

  if (mounted) {
    return (
      <div className={className} hidden={hidden}>
        <ViewSection
          section={section}
          entityId={entityId}
          entity={entity}
          summary={summary}
          telemetry={telemetry}
          anchorId={anchorId}
        />
      </div>
    );
  }

  return (
    <div className={className}>
      {/*
        The per-section isolation, extended over the skeleton phase.
        `ViewSection`'s own boundary is a descendant of this component and so
        cannot cover the deferred branch; without this one, a throw while a
        section is a placeholder takes the page. No `QueryErrorResetBoundary`
        pairing here: a skeleton issues no queries, so there is nothing to reset.
      */}
      <FeatureErrorBoundary
        feature={`EntityView:skeleton:${section.component}:${section.id}`}
        fallback={<FeatureErrorFallback feature={section.label || section.id} />}
      >
        <SectionSkeleton
          section={section}
          summary={summary}
          anchorId={anchorId}
          anchorLabel={anchorLabel}
          observerRef={ref}
        />
      </FeatureErrorBoundary>
    </div>
  );
}
