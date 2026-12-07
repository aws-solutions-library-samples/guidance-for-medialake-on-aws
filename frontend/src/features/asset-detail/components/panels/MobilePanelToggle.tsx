/**
 * MobilePanelToggle Component
 *
 * Toggle button to switch between left and right panels on mobile (<1024px).
 * Supports swipe gestures between panels.
 *
 * @requirements 18.3, 18.5
 */

import { useRef, useEffect, useCallback } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { PanelLeft, PanelRight } from 'lucide-react';

export interface MobilePanelToggleProps {
  /** Currently active panel */
  activePanel: 'left' | 'right';
  /** Callback to toggle between panels */
  onToggle: () => void;
  /** Callback to set specific panel */
  onSetPanel: (panel: 'left' | 'right') => void;
  /** Whether swipe gestures are enabled */
  enableSwipe?: boolean;
  /** Optional className */
  className?: string;
}

/**
 * MobilePanelToggle component
 */
export function MobilePanelToggle({
  activePanel,
  onToggle,
  onSetPanel,
  enableSwipe = true,
  className,
}: MobilePanelToggleProps) {
  const { t } = useI18n(['assets', 'common']);
  const touchStartX = useRef<number | null>(null);
  const touchStartY = useRef<number | null>(null);

  // Keep onToggle available for future use
  void onToggle;

  // Swipe gesture handling
  const handleTouchStart = useCallback((e: TouchEvent) => {
    touchStartX.current = e.touches[0].clientX;
    touchStartY.current = e.touches[0].clientY;
  }, []);

  const handleTouchEnd = useCallback(
    (e: TouchEvent) => {
      if (touchStartX.current === null || touchStartY.current === null) return;

      const touchEndX = e.changedTouches[0].clientX;
      const touchEndY = e.changedTouches[0].clientY;

      const deltaX = touchEndX - touchStartX.current;
      const deltaY = touchEndY - touchStartY.current;

      // Only trigger if horizontal swipe is dominant and significant
      const minSwipeDistance = 50;
      if (Math.abs(deltaX) > Math.abs(deltaY) && Math.abs(deltaX) > minSwipeDistance) {
        if (deltaX > 0) {
          // Swipe right - show left panel
          onSetPanel('left');
        } else {
          // Swipe left - show right panel
          onSetPanel('right');
        }
      }

      touchStartX.current = null;
      touchStartY.current = null;
    },
    [onSetPanel]
  );

  // Set up swipe gesture listeners
  useEffect(() => {
    if (!enableSwipe) return;

    document.addEventListener('touchstart', handleTouchStart, { passive: true });
    document.addEventListener('touchend', handleTouchEnd, { passive: true });

    return () => {
      document.removeEventListener('touchstart', handleTouchStart);
      document.removeEventListener('touchend', handleTouchEnd);
    };
  }, [enableSwipe, handleTouchStart, handleTouchEnd]);

  return (
    <div
      className={clsx(
        'flex items-center gap-1 p-1 rounded-lg',
        'bg-[var(--surface-bg)] border border-[var(--surface-border)]',
        className
      )}
      role="tablist"
      aria-label={t('ACCESSIBILITY.PANEL_SELECTION')}
    >
      {/* Left panel button */}
      <button
        type="button"
        onClick={() => onSetPanel('left')}
        role="tab"
        aria-selected={activePanel === 'left'}
        aria-controls="left-panel"
        className={clsx(
          'flex items-center gap-2 px-3 py-1.5 rounded-md text-sm',
          'transition-colors duration-150',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
          activePanel === 'left'
            ? 'bg-surface text-text shadow-sm'
            : 'text-text-secondary hover:text-text hover:bg-[var(--surface-bg-hover)]'
        )}
      >
        <PanelLeft className="w-4 h-4" aria-hidden="true" />
        <span className="hidden sm:inline">{t('PANEL.DETAILS')}</span>
      </button>

      {/* Right panel button */}
      <button
        type="button"
        onClick={() => onSetPanel('right')}
        role="tab"
        aria-selected={activePanel === 'right'}
        aria-controls="right-panel"
        className={clsx(
          'flex items-center gap-2 px-3 py-1.5 rounded-md text-sm',
          'transition-colors duration-150',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
          activePanel === 'right'
            ? 'bg-surface text-text shadow-sm'
            : 'text-text-secondary hover:text-text hover:bg-[var(--surface-bg-hover)]'
        )}
      >
        <PanelRight className="w-4 h-4" aria-hidden="true" />
        <span className="hidden sm:inline">{t('PANEL.AI_EDIT')}</span>
      </button>

      {/* Swipe hint for touch devices */}
      {enableSwipe && <span className="sr-only">{t('PANEL.SWIPE_HINT')}</span>}
    </div>
  );
}
