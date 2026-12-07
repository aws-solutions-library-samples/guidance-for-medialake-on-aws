/**
 * AssetNavigation Component
 *
 * Previous/Next navigation buttons with keyboard hints.
 *
 * @requirements 2.6
 */

import { clsx } from 'clsx';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { useI18n } from '@/i18n';
import type { NavigationContext } from '../../types';

export interface AssetNavigationProps {
  /** Navigation context with asset list */
  context?: NavigationContext | null;
  /** Navigate to previous asset */
  onPrevious?: () => void;
  /** Navigate to next asset */
  onNext?: () => void;
  /** Show keyboard hints */
  showHints?: boolean;
  /** Optional className */
  className?: string;
}

/**
 * AssetNavigation component
 */
export function AssetNavigation({
  context,
  onPrevious,
  onNext,
  showHints = true,
  className,
}: AssetNavigationProps) {
  const { t } = useI18n(['common', 'assets']);

  // Only show if we have a navigation context with asset list
  if (!context?.assetIds || context.assetIds.length <= 1) {
    return null;
  }

  const currentIndex = context.currentIndex ?? 0;
  const hasPrevious = currentIndex > 0;
  const hasNext = currentIndex < context.assetIds.length - 1;

  const buttonClass = clsx(
    'flex items-center gap-1 px-2 py-1.5 rounded-lg text-sm',
    'transition-colors duration-150',
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
    'disabled:opacity-40 disabled:cursor-not-allowed'
  );

  const enabledClass = 'text-text-secondary hover:text-text hover:bg-surface';

  return (
    <div
      className={clsx('flex items-center gap-1', className)}
      role="navigation"
      aria-label={t('ACCESSIBILITY.ASSET_NAVIGATION')}
    >
      {/* Previous button */}
      <button
        type="button"
        onClick={onPrevious}
        disabled={!hasPrevious}
        className={clsx(buttonClass, hasPrevious && enabledClass)}
        aria-label={t('ACCESSIBILITY.PREVIOUS_ASSET')}
        title={
          showHints ? t('NAVIGATION.PREVIOUS_KEYBOARD_HINT') : t('ACCESSIBILITY.PREVIOUS_ASSET')
        }
      >
        <ChevronLeft className="w-5 h-5" />
        {showHints && <span className="hidden lg:inline text-xs text-text-secondary/70">←</span>}
      </button>

      {/* Position indicator */}
      <span className="text-xs text-text-secondary px-2">
        {currentIndex + 1} / {context.assetIds.length}
      </span>

      {/* Next button */}
      <button
        type="button"
        onClick={onNext}
        disabled={!hasNext}
        className={clsx(buttonClass, hasNext && enabledClass)}
        aria-label={t('ACCESSIBILITY.NEXT_ASSET')}
        title={showHints ? t('NAVIGATION.NEXT_KEYBOARD_HINT') : t('ACCESSIBILITY.NEXT_ASSET')}
      >
        {showHints && <span className="hidden lg:inline text-xs text-text-secondary/70">→</span>}
        <ChevronRight className="w-5 h-5" />
      </button>
    </div>
  );
}
