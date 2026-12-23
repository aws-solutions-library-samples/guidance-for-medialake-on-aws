/**
 * JumpBar — the sticky jump-chip bar.
 *
 * Renders **iff ≥2 groups have visible members** (`shouldRenderJumpBar`). One chip
 * per band, in band order, which is document order by construction.
 *
 * ## Why this is hand-composed rather than built on an existing chip
 *
 * Nothing in the repo is a clean fit. `Chip.tsx` is a non-interactive `<span>` with
 * an optional close button — not a control. `Tabs.tsx` implies `tabpanel`
 * show/hide semantics, which is wrong for groups that are all simultaneously
 * visible on one continuous scroll (EXPERIENCE: "There are no true tab panels").
 *
 * `primitives/Toolbar.tsx` IS a fit and is composed: it wraps RAC `Toolbar`, whose
 * `useToolbar` supplies `role="toolbar"` (which DESIGN mandates) plus Arrow-key
 * roving focus over any focusable children — so plain `<button>` chips get
 * keyboard navigation for free. It sits inside a `<nav>` so the bar is also a
 * navigation landmark, which is what it is.
 *
 * Focus-ring classes are lifted from `SegmentRail` so in-page navigation chips look
 * the same wherever they appear.
 *
 * ## The focus rule (EXPERIENCE, stated once)
 *
 * Chip activation anchor-scrolls **AND** moves focus to the group header (a
 * single-section group: the section's own heading). Scrollspy NEVER moves focus.
 * The ordering here follows `VersionDeck` exactly: `scrollIntoView` is called
 * OPTIONALLY (`?.`) because jsdom does not implement it and a missing scroll must
 * not take the focus move down with it, then `focus({ preventScroll: true })` so
 * the browser does not fight the smooth scroll already in flight.
 *
 * ## Author-entered content
 *
 * `chipLabel ?? label` is author-entered, so it renders as plain text children —
 * escaped at the component boundary, as entered. No
 * `dangerouslySetInnerHTML` anywhere near this file.
 */

import { useRef } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Toolbar } from '@/shared/components/ui/primitives';
import { JUMP_BAR_HEIGHT_PX, stickyTopStyle } from './anchors';
import type { PrimaryCount } from './groupCounts';
import type { SectionBand } from './layout';
import { edgeFadeStyle, useScrollEdges } from './scrollEdges';
import { trackJumpChip } from './telemetry';

interface JumpBarProps {
  /** One chip per band, in band order. */
  bands: readonly SectionBand[];
  /** Chip counts by group id; `null` = countless, render no badge. */
  counts: Map<string, PrimaryCount>;
  /** The group the scrollspy currently reports, or `null`. */
  activeGroupId: string | null;
  /** Scroll to + focus the group's anchor. Owned by `ContentRegion`. */
  onActivate: (groupId: string) => void;
}

export function JumpBar({ bands, counts, activeGroupId, onActivate }: JumpBarProps) {
  const { t } = useI18n('entities');
  const barLabel = t('VIEW_RENDERER.JUMP_BAR_LABEL');
  // On a narrow screen the chips overflow and the last one is cut off. A fade on the side
  // with more content says the row scrolls (`scrollEdges.ts`); paint only, so focus order
  // and accessible names are unchanged.
  const navRef = useRef<HTMLElement>(null);
  const edges = useScrollEdges(navRef, '[role="toolbar"]');

  return (
    <nav
      ref={navRef}
      aria-label={barLabel}
      data-testid="entity-view-jump-bar"
      // Sticky INSIDE `<main>`'s scroller, offset by the fixed top chrome.
      // `<main>` scrolls, but its padding box still starts at y=0 — inside
      // `TopBar`'s 9…79px band — so `top: 0` would pin the bar behind the chrome.
      // `stickyTopStyle()` is the one place that offset is stated (`anchors.ts`).
      //
      // The height is set from the same constant that declares `--ev-jump-bar-h`,
      // so the bar's box and the anchor offset cannot drift apart.
      className="surface-backdrop sticky z-10 border-b border-[var(--surface-border)]"
      style={{ ...stickyTopStyle(), height: `${JUMP_BAR_HEIGHT_PX}px` }}
    >
      <Toolbar
        aria-label={barLabel}
        style={edgeFadeStyle(edges, typeof document !== 'undefined' && document.dir === 'rtl')}
        data-edge-start={edges.start ? 'true' : 'false'}
        data-edge-end={edges.end ? 'true' : 'false'}
        // `overflow-x-auto` unconditionally rather than gated at `md`: it only
        // engages on overflow, so it is behaviourally identical to the design system's
        // md-gated horizontal scroll, with one fewer breakpoint to keep in step.
        //
        // `gap-0` is a real override now. It used to be an inline
        // `style={{ gap: '0px' }}`, because `primitives/Toolbar` composed with
        // `clsx` — both gap classes reached the element and Tailwind's scale
        // ordering let `gap-2` win, so the class looked applied and did nothing.
        // The primitive composes with `cn` (tailwind-merge) now.
        className="scrollbar-thin h-full gap-0 overflow-x-auto"
      >
        {bands.map((band) => {
          const groupId = band.group.id;
          const isActive = groupId === activeGroupId;
          const count = counts.get(groupId) ?? null;
          // `id` is the final defensive fallback: `label` is required by the
          // schema, but an empty string satisfies `type: string`.
          const label = band.group.chipLabel || band.group.label || groupId;
          return (
            <button
              key={groupId}
              type="button"
              // `'true'`, not `'page'`: this is in-page group navigation, not a
              // link to the current page. The repo uses both values; the choice
              // is pinned by a test.
              aria-current={isActive ? 'true' : undefined}
              aria-label={
                count === null ? label : t('VIEW_RENDERER.JUMP_CHIP_LABEL', { label, count })
              }
              data-testid={`jump-chip-${groupId}`}
              onClick={() => {
                trackJumpChip(groupId);
                onActivate(groupId);
              }}
              // The vertical box is `JUMP_BAR_BOX`, spelled out: `pt-2` (8) +
              // the label's PINNED `leading-[17px]` (17) + `pb-[7px]` (7) +
              // `border-b-2` (2) = 34px, which is the nav's content box once its
              // 1px hairline is taken out of the 35px. `border-b-2` is on every
              // chip (transparent when inactive) so activating one adds no
              // height, and the design system's 9px bottom pad is spent as 7px + that 2px
              // rather than stacked on top of it.
              className={clsx(
                'flex h-full shrink-0 items-center gap-1.5 whitespace-nowrap border-b-2 px-3.5 pb-[7px] pt-2',
                'text-[11.5px] font-bold leading-[17px] transition-colors',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
                isActive
                  ? 'border-[var(--color-primary)] text-text'
                  : 'border-transparent text-text-secondary hover:text-text'
              )}
            >
              <span className="leading-[17px]">{label}</span>
              {count !== null ? (
                <span
                  // The accessible name already carries the pluralized count, so
                  // the badge is decorative to assistive tech.
                  aria-hidden="true"
                  data-testid={`jump-chip-count-${groupId}`}
                  className="rounded-full bg-[var(--surface-bg)] px-1.5 font-mono text-micro-1 text-ev-micro-muted"
                >
                  {count}
                </span>
              ) : null}
            </button>
          );
        })}
      </Toolbar>
    </nav>
  );
}
