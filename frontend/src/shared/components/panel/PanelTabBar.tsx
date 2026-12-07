/**
 * PanelTabBar — Icon + label tab switcher for side panels.
 *
 * Renders a horizontal row of tab buttons (icon stacked over label) with full
 * WAI-ARIA `tablist` / `tab` semantics: roving tabindex, arrow / Home / End
 * keyboard navigation, and `aria-selected` / `aria-controls` wiring. Automatic
 * activation (selection follows focus) is used for a snappy feel.
 *
 * Controlled via `activeTab` + `onTabChange`. The active indicator uses
 * semantic tokens (no hardcoded palette colours).
 */

import { memo, useCallback, useRef, type KeyboardEvent } from 'react';
import { clsx } from 'clsx';
import { getPanelTabId, getPanelTabPanelId } from './tabIds';
import type { PanelTabDescriptor } from './types';

/**
 * Icon size, in px, for every panel tab on every rail.
 *
 * Pinned so the two rails cannot disagree. This — together with the fixed row
 * height below — is what actually makes the rails match. An earlier fix also
 * capped each tab's WIDTH, because with uncapped `flex-1` a rail with three tabs
 * grew its buttons and the icons *looked* bigger than the four-tab rail's. Width
 * is no longer capped (the tabs fill the rail), so the guarantee rests entirely
 * on this constant and on TAB_BAR_HEIGHT: the glyph and the box are fixed, and
 * only the hit area varies with the tab count.
 */
const TAB_ICON_SIZE = 16;

/**
 * Height of the tab row, in px — identical on both rails.
 *
 * Fixed, not a minimum. As a `min-h` the right rail grew taller than the left
 * whenever a label wrapped to two lines ("Asset Metadata", "Segment Metadata",
 * "Comments & Reviews" all did), so the two panel bodies started at different
 * heights on the same screen.
 *
 * 56px matches `AssetDetailHeader`'s `h-14`, so the two rails and the bar above
 * the media all share a top AND a bottom edge. Keep them in step: if the header
 * height changes, change this with it.
 */
const TAB_BAR_HEIGHT = 56;

/**
 * Height of the label block, in px — two lines at `leading-tight`.
 *
 * RESERVED on every tab, whether or not its label wraps. That is what keeps the
 * icons on one baseline: if the block were auto-height, the single-line tabs
 * would centre their icons lower than a wrapped neighbour's, and a rail with one
 * long label would look misaligned. Costs nothing, because the row height is
 * pinned to the header regardless.
 */
const LABEL_BLOCK_HEIGHT = 25;

export interface PanelTabBarProps {
  /** Tabs to render */
  tabs: PanelTabDescriptor[];
  /** Currently active tab id */
  activeTab: string;
  /** Called with the id of a newly selected tab */
  onTabChange: (id: string) => void;
  /** Accessible label for the tablist */
  ariaLabel: string;
  /** Prefix used to derive tab / tabpanel element ids */
  idPrefix: string;
  /** Additional CSS classes for the tablist container */
  className?: string;
}

export const PanelTabBar = memo(function PanelTabBar({
  tabs,
  activeTab,
  onTabChange,
  ariaLabel,
  idPrefix,
  className,
}: PanelTabBarProps) {
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);

  const handleKeyDown = useCallback(
    (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
      let nextIndex: number;

      switch (event.key) {
        case 'ArrowRight':
        case 'ArrowDown':
          nextIndex = (index + 1) % tabs.length;
          break;
        case 'ArrowLeft':
        case 'ArrowUp':
          nextIndex = (index - 1 + tabs.length) % tabs.length;
          break;
        case 'Home':
          nextIndex = 0;
          break;
        case 'End':
          nextIndex = tabs.length - 1;
          break;
        default:
          return;
      }

      event.preventDefault();
      const next = tabs[nextIndex];
      if (next) {
        onTabChange(next.id);
        tabRefs.current[nextIndex]?.focus();
      }
    },
    [tabs, onTabChange]
  );

  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      aria-orientation="horizontal"
      // Fixed height + `items-stretch`: every tab is exactly as tall as the row,
      // on both rails, regardless of label length. `justify-center` is gone —
      // the tabs now spread across the full rail width instead of huddling in
      // the middle with dead margins either side.
      style={{ height: TAB_BAR_HEIGHT }}
      className={clsx('flex items-stretch gap-1 px-1.5 shrink-0', className)}
    >
      {tabs.map((tab, index) => {
        const isActive = tab.id === activeTab;
        const Icon = tab.icon;
        return (
          <button
            key={tab.id}
            ref={(el) => {
              tabRefs.current[index] = el;
            }}
            type="button"
            role="tab"
            id={getPanelTabId(idPrefix, tab.id)}
            aria-selected={isActive}
            aria-controls={getPanelTabPanelId(idPrefix, tab.id)}
            aria-label={tab.ariaLabel}
            // The full name, for when a narrow rail truncates the short label.
            // Prefers `ariaLabel` because that is where the long form lives.
            title={tab.ariaLabel ?? tab.label}
            tabIndex={isActive ? 0 : -1}
            onClick={() => onTabChange(tab.id)}
            onKeyDown={(event) => handleKeyDown(event, index)}
            className={clsx(
              // Uncapped `flex-1`: the tabs divide the rail evenly and fill it.
              // Width therefore varies with the tab count — which is fine now
              // that the icon size and the row height are both pinned, so the
              // only thing that changes is how much space there is to click.
              'group relative flex-1 min-w-0 flex flex-col items-center justify-center gap-0.5',
              // px-0.5, not px-1: at four tabs in a ~320px rail every pixel of
              // text width counts, and the gap-1 between tabs already separates
              // them visually.
              'px-0.5 rounded-lg',
              'transition-colors duration-200',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset',
              // No filled box when active — matches the primary nav rail, which
              // signals the current item with a glowing primary-coloured icon.
              // The underline below carries the selection non-colour-dependently.
              isActive ? 'text-primary' : 'text-text-secondary hover:text-primary hover:bg-surface'
            )}
          >
            <span
              data-panel-tab-icon=""
              className="transition-transform duration-200 group-hover:scale-110"
              style={
                isActive
                  ? {
                      // Same glow recipe as the primary nav's active icon, scaled
                      // to this smaller glyph (14px there for a 20px icon).
                      filter:
                        'drop-shadow(0 0 12px color-mix(in srgb, var(--color-primary) 80%, transparent))',
                    }
                  : undefined
              }
            >
              <Icon size={TAB_ICON_SIZE} aria-hidden="true" className="flex-shrink-0" />
            </span>
            {/* Fixed two-line block (see LABEL_BLOCK_HEIGHT): wraps when it must,
                reserves the space when it doesn't, so every icon sits on one
                baseline. `title` carries the full text if two lines still clip. */}
            <span
              data-panel-tab-label=""
              className={clsx(
                'w-full text-center text-[10px] leading-tight line-clamp-2',
                isActive ? 'font-medium' : undefined
              )}
              style={{ height: LABEL_BLOCK_HEIGHT }}
            >
              {tab.label}
            </span>
            {/* Selection indicator. Not colour alone (WCAG 1.4.1): the underline
                is a shape cue, so the tab still reads as selected without relying
                on the primary hue being distinguishable. */}
            {isActive && (
              <span
                data-panel-tab-indicator=""
                aria-hidden="true"
                className="absolute inset-x-2 bottom-0 h-0.5 rounded-full bg-primary"
              />
            )}
          </button>
        );
      })}
    </div>
  );
});
