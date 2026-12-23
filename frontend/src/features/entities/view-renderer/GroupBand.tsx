/**
 * GroupBand — the runtime group header, and the band it labels.
 *
 * A group is a **full-width band** of the page in BOTH arrangements (EXPERIENCE →
 * the grouping model). The band label is the jump chip's anchor and focus target:
 * `tabindex="-1"`, carrying the anchor id and the scroll offset that keeps it
 * clear of the sticky bar.
 *
 * ## Deliberately not a heading element
 *
 * DESIGN puts the band label above the members' FULL section headers, with "no
 * third heading treatment". Sections already own the `<h2>` tier, and
 * promoting the band to `<h2>` as well would flatten two tiers into one while
 * demoting nothing; changing `ViewSection`'s heading level is outside this story.
 * So the band is a `role="group"` named by its own label — screen readers still
 * get the grouping and the aggregate count, and the heading outline is untouched.
 *
 * ## A band with one member left on the page draws no label
 *
 * A group whose other members hid themselves when empty is the same case as the
 * single-section group below, reached at run time: the label would sit directly above the
 * one heading it repeats, under a tab that says it a third time. `collapsed` keeps the
 * label in the tree (the chip still has its target, a screen reader still gets the group's
 * name and count) and takes it off the screen.
 *
 * ## No band for a single-section group
 *
 * That case never reaches this component. DESIGN: a single-section group's header
 * "collapses into the section's own heading (no separate element)", so
 * `ContentRegion` hands the anchor id to the section instead. Rendering an empty
 * band would be the chrome an all-hidden group must drop.
 */

import type { ReactNode } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { anchorScrollStyle } from './anchors';
import type { PrimaryCount } from './groupCounts';
import type { ViewGroup } from './types';

interface GroupBandProps {
  group: ViewGroup;
  /** The DOM id the group's jump chip scrolls to and focuses. */
  anchorId: string;
  /** Aggregate count, or `null` for an all-countless group (renders no count). */
  count: PrimaryCount;
  /** The group's members, already laid out by the arrangement. */
  /** Take the whole band off the page (every section in it hides itself when empty). */
  hidden?: boolean;
  /**
   * Only ONE member is on the page (the rest hid themselves when empty), so the label
   * above it would only repeat the tab and that member's own heading. The label is kept
   * for assistive technology and as the jump chip's target, and is not drawn.
   */
  collapsed?: boolean;
  children: ReactNode;
  className?: string;
}

export function GroupBand({
  group,
  anchorId,
  count,
  children,
  className,
  hidden,
  collapsed,
}: GroupBandProps) {
  const { t } = useI18n('entities');
  const label = group.label || group.id;

  return (
    <div
      role="group"
      hidden={hidden}
      aria-labelledby={anchorId}
      data-testid={`view-group-${group.id}`}
      className={clsx('mb-7', className)}
    >
      <div
        id={anchorId}
        tabIndex={-1}
        style={anchorScrollStyle()}
        data-testid={`view-group-band-${group.id}`}
        data-collapsed={collapsed ? 'true' : 'false'}
        className={
          collapsed
            ? 'sr-only'
            : clsx('mb-2 flex items-baseline gap-2 border-b pb-1', 'border-[var(--surface-border)]')
        }
      >
        {/*
          micro-2 is the uppercase machine-label tier (8.5px). `text-ev-micro-muted`
          rather than `text-text-tertiary`: tertiary fails AA below `text-xs` in 16
          of 28 theme × mode combos.
        */}
        <span className="text-micro-2 font-extrabold uppercase tracking-[0.1em] text-ev-micro-muted">
          {label}
        </span>
        {count !== null ? (
          <span
            className="font-mono text-micro-1 text-ev-micro-muted"
            aria-label={t('VIEW_RENDERER.GROUP_COUNT', { count })}
            data-testid={`view-group-count-${group.id}`}
          >
            {count}
          </span>
        ) : null}
      </div>
      {children}
    </div>
  );
}
