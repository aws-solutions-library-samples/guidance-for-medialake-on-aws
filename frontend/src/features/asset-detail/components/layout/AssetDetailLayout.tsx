/**
 * AssetDetailLayout Component
 *
 * Responsive grid layout with one stable mount for each side panel. Reordering keyed
 * siblings across wide, compact, and stacked modes preserves panel-owned editor state
 * and keeps DOM order aligned with visual and keyboard focus order.
 *
 * **Panel widths are NOT set here.** Each panel writes its own width through
 * `SidePanel`, driven by the store; this component only lays out the row and
 * exposes it for measurement via `rowRef`. It previously accepted
 * `leftPanelOpen`/`rightPanelOpen`/`leftPanelWidth`/`rightPanelWidth` and used
 * none of them — four props the page dutifully passed into a void, which read as
 * though the geometry were controlled from here. They are gone; `rowRef` is what
 * the layout genuinely owes its caller, because the row's width is the
 * denominator the fractional layout presets resolve against.
 *
 * @requirements 1.1, 1.5, 12.1, 12.5, 18.1, 18.3
 */

import { clsx } from 'clsx';
import { ReactNode, type Ref } from 'react';
import { useI18n } from '@/i18n';
import { MobilePanelToggle } from '../panels/MobilePanelToggle';

export interface AssetDetailLayoutProps {
  /** Left panel content */
  leftPanel?: ReactNode;
  /** Center content (player) */
  centerContent: ReactNode;
  /** Right panel content */
  rightPanel?: ReactNode;
  /** Header content */
  header?: ReactNode;
  /** Handle on the measured layout row. */
  rowRef?: Ref<HTMLDivElement>;
  /** Whether to show both panels (wide desktop) */
  showBothPanels?: boolean;
  /** Keep the selected panel beside the stage on compact desktop widths. */
  inlineSinglePanel?: boolean;
  /** Full-width selected panel below the media stage on supported tablets. */
  tabletStacked?: boolean;
  /** Active panel for single-panel mode */
  activePanel?: 'left' | 'right';
  /** Toggle active panel callback */
  onToggleActivePanel?: () => void;
  /** Set active panel callback */
  onSetActivePanel?: (panel: 'left' | 'right') => void;
  /** Optional className */
  className?: string;
}

export function AssetDetailLayout({
  leftPanel,
  centerContent,
  rightPanel,
  header,
  rowRef,
  showBothPanels = true,
  inlineSinglePanel = false,
  tabletStacked = false,
  activePanel = 'right',
  onToggleActivePanel,
  onSetActivePanel,
  className,
}: AssetDetailLayoutProps) {
  const { t } = useI18n('common');
  const showLeft = Boolean(leftPanel) && (showBothPanels || activePanel === 'left');
  const showRight = Boolean(rightPanel) && (showBothPanels || activePanel === 'right');

  const left = showLeft ? (
    <aside
      key="left-panel"
      id="left-panel"
      className={clsx(
        'min-w-0',
        showBothPanels && 'col-start-1 row-start-1 row-span-2 h-full',
        !showBothPanels && inlineSinglePanel && 'col-start-1 row-start-1 row-span-3 h-full',
        tabletStacked && 'col-start-1 row-start-4 h-full min-h-0 w-full',
        !tabletStacked &&
          !showBothPanels &&
          !inlineSinglePanel &&
          'col-start-1 row-start-2 min-h-0 overflow-y-auto'
      )}
      data-onboarding="assets-detail-left"
    >
      {leftPanel}
    </aside>
  ) : null;

  const right = showRight ? (
    <aside
      key="right-panel"
      id="right-panel"
      className={clsx(
        'min-w-0',
        showBothPanels && 'col-start-3 row-start-1 row-span-2 h-full',
        !showBothPanels && inlineSinglePanel && 'col-start-2 row-start-1 row-span-3 h-full',
        tabletStacked && 'col-start-1 row-start-4 h-full min-h-0 w-full',
        !tabletStacked &&
          !showBothPanels &&
          !inlineSinglePanel &&
          'col-start-1 row-start-4 min-h-0 overflow-y-auto'
      )}
      data-onboarding="assets-detail-right"
    >
      {rightPanel}
    </aside>
  ) : null;

  const toggle =
    !showBothPanels && onToggleActivePanel && onSetActivePanel ? (
      <div
        key="panel-toggle"
        className={clsx(
          'flex-shrink-0 bg-surface px-4 py-2 border-b border-border',
          tabletStacked && 'col-start-1 row-start-1',
          !tabletStacked &&
            inlineSinglePanel &&
            activePanel === 'left' &&
            'col-start-2 row-start-1',
          !tabletStacked &&
            inlineSinglePanel &&
            activePanel === 'right' &&
            'col-start-1 row-start-1',
          !tabletStacked && !inlineSinglePanel && 'col-start-1 row-start-1'
        )}
      >
        <MobilePanelToggle
          activePanel={activePanel}
          onToggle={onToggleActivePanel}
          onSetPanel={onSetActivePanel}
          enableSwipe={!tabletStacked}
        />
      </div>
    ) : null;

  const headerContent = header ? (
    <div
      key="header"
      className={clsx(
        'relative z-20 flex-shrink-0 min-w-0',
        showBothPanels && 'col-start-2 row-start-1',
        tabletStacked && 'col-start-1 row-start-2',
        !tabletStacked &&
          !showBothPanels &&
          inlineSinglePanel &&
          activePanel === 'left' &&
          'col-start-2 row-start-2',
        !tabletStacked &&
          !showBothPanels &&
          inlineSinglePanel &&
          activePanel === 'right' &&
          'col-start-1 row-start-2',
        !tabletStacked &&
          !showBothPanels &&
          !inlineSinglePanel &&
          activePanel === 'left' &&
          'col-start-1 row-start-3',
        !tabletStacked &&
          !showBothPanels &&
          !inlineSinglePanel &&
          activePanel === 'right' &&
          'col-start-1 row-start-2'
      )}
      data-onboarding="assets-detail-header"
    >
      {header}
    </div>
  ) : null;

  const player = (
    <section
      key="player"
      className={clsx(
        'min-h-0 min-w-0 overflow-hidden',
        showBothPanels && 'col-start-2 row-start-2',
        tabletStacked && 'col-start-1 row-start-3',
        !tabletStacked &&
          !showBothPanels &&
          inlineSinglePanel &&
          activePanel === 'left' &&
          'col-start-2 row-start-3',
        !tabletStacked &&
          !showBothPanels &&
          inlineSinglePanel &&
          activePanel === 'right' &&
          'col-start-1 row-start-3',
        !tabletStacked &&
          !showBothPanels &&
          !inlineSinglePanel &&
          activePanel === 'left' &&
          'col-start-1 row-start-4',
        !tabletStacked &&
          !showBothPanels &&
          !inlineSinglePanel &&
          activePanel === 'right' &&
          'col-start-1 row-start-3'
      )}
      aria-label={t('ACCESSIBILITY.MEDIA_PLAYER')}
      role="region"
    >
      {centerContent}
    </section>
  );

  const activeSide = activePanel === 'left' ? left : right;
  const children = showBothPanels
    ? [left, headerContent, player, right]
    : tabletStacked
      ? [toggle, headerContent, player, activeSide]
      : activePanel === 'left'
        ? [
            inlineSinglePanel ? left : toggle,
            inlineSinglePanel ? toggle : left,
            headerContent,
            player,
          ]
        : [toggle, headerContent, player, right];

  return (
    <div
      ref={rowRef}
      className={clsx(
        'grid h-full overflow-hidden gap-x-[18px]',
        showBothPanels && 'grid-cols-[auto_minmax(0,1fr)_auto] grid-rows-[auto_minmax(0,1fr)]',
        tabletStacked &&
          'grid-cols-1 grid-rows-[auto_auto_minmax(280px,1fr)_clamp(240px,34vh,320px)] gap-x-0 gap-y-2',
        !tabletStacked &&
          !showBothPanels &&
          inlineSinglePanel &&
          activePanel === 'left' &&
          'grid-cols-[auto_minmax(0,1fr)] grid-rows-[auto_auto_minmax(0,1fr)]',
        !tabletStacked &&
          !showBothPanels &&
          inlineSinglePanel &&
          activePanel === 'right' &&
          'grid-cols-[minmax(0,1fr)_auto] grid-rows-[auto_auto_minmax(0,1fr)]',
        !tabletStacked &&
          !showBothPanels &&
          !inlineSinglePanel &&
          activePanel === 'left' &&
          'grid-cols-1 grid-rows-[auto_minmax(0,1fr)_auto_minmax(220px,40%)] gap-x-0',
        // Phone, right panel: the stage keeps at least 220 px (an `auto` panel row took
        // every pixel and the preview disappeared); the panel row scrolls.
        !tabletStacked &&
          !showBothPanels &&
          !inlineSinglePanel &&
          activePanel === 'right' &&
          'grid-cols-1 grid-rows-[auto_auto_minmax(220px,40%)_minmax(0,1fr)] gap-x-0',
        className
      )}
      role="region"
      aria-label={t('ACCESSIBILITY.ASSET_DETAIL_VIEW')}
    >
      {children}
    </div>
  );
}
