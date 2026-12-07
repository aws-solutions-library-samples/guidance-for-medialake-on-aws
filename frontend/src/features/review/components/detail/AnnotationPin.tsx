/**
 * AnnotationPin — absolute-positioned pin overlay for image/video annotations.
 *
 * Pins are focusable so keyboard users can cycle through them, and selecting
 * a pin scrolls the owning conversation thread into view via the `onSelect`
 * callback.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';

interface AnnotationPinProps {
  /** Display index (1-based) shown inside the pin. */
  index: number;
  /** Normalized position 0–1 on both axes. */
  x: number;
  y: number;
  resolved?: boolean;
  isActive?: boolean;
  onSelect: () => void;
  authorName?: string;
}

export function AnnotationPin({
  index,
  x,
  y,
  resolved,
  isActive,
  onSelect,
  authorName,
}: AnnotationPinProps) {
  const { t } = useI18n('review');

  return (
    <button
      type="button"
      onClick={onSelect}
      aria-label={t('ANNOTATION.PIN_LABEL', {
        index,
        name: authorName ?? t('ANNOTATION.UNKNOWN_AUTHOR'),
      })}
      aria-pressed={isActive}
      className={clsx(
        'absolute z-10 inline-flex h-7 w-7 -translate-x-1/2 -translate-y-1/2',
        'items-center justify-center rounded-full text-xs font-semibold',
        'ring-2 ring-white shadow-md',
        'transition-transform duration-200 hover:scale-110',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-[var(--color-primary)]',
        resolved
          ? 'bg-status-success-text text-text-on-primary'
          : 'bg-[var(--color-primary)] text-text-on-primary',
        isActive && 'scale-110'
      )}
      style={{ left: `${x * 100}%`, top: `${y * 100}%` }}
    >
      {index}
    </button>
  );
}
