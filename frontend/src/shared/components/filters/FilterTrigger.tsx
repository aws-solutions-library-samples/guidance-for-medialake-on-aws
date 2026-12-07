/**
 * FilterTrigger — the popover button for a filter control.
 *
 * Its whole job is the count badge. A filter behind a popover is invisible while
 * closed, so the trigger has to say that it is narrowing something — and say it in
 * the ACCESSIBLE NAME too, not only as a badge, because a screen-reader user needs
 * to know before deciding whether to open it.
 *
 * Shared rather than inlined because a grouped panel ("More", holding several axes)
 * needs the same affordance with a summed count, and that is exactly where an
 * unbadged trigger would recreate the hidden-active-filter defect: several filters
 * behind one button with nothing on it to say so.
 */

import { ChevronDown } from 'lucide-react';
import { clsx } from 'clsx';

import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';

export interface FilterTriggerProps {
  label: string;
  /** How many selections this control currently holds. 0 hides the badge. */
  activeCount: number;
  /**
   * `inline` (default) puts the axis name in the button — a compact chip for a
   * toolbar. `field` styles it like an `Input`/`Select` so it can sit under a
   * `FilterField` caption in a labelled filter row; in that mode the button shows
   * the current VALUE and the axis name comes from the caption above it.
   */
  presentation?: 'inline' | 'field';
  /** Current value summary, shown in `field` presentation (e.g. "All statuses"). */
  valueLabel?: string;
  isDisabled?: boolean;
  className?: string;
}

export function FilterTrigger({
  label,
  activeCount,
  presentation = 'inline',
  valueLabel,
  isDisabled,
  className,
}: FilterTriggerProps) {
  const { t } = useI18n('common');

  // The accessible name carries the axis in BOTH presentations, because in `field`
  // mode the visible axis name is a decorative caption the button is not tied to.
  const accessibleName =
    activeCount > 0 ? t('FILTERS.AXIS_WITH_COUNT', { axis: label, amount: activeCount }) : label;

  if (presentation === 'field') {
    return (
      <Button
        variant="unstyled"
        isDisabled={isDisabled}
        // Announces the axis AND its current value, the way RAC's own Select does
        // ("Status, All statuses, button") — the value is the point of this control, so
        // a name of just "Status" would hide it from anyone not looking at the caption.
        aria-label={valueLabel ? `${accessibleName}, ${valueLabel}` : accessibleName}
        className={clsx(
          surfaceClasses('input'),
          'flex w-full items-center gap-2 px-3 py-2 text-left text-sm',
          'text-[var(--color-text)]',
          'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]/40',
          'data-[disabled]:opacity-50',
          className
        )}
      >
        <span aria-hidden="true" className="min-w-0 flex-1 truncate">
          {valueLabel}
        </span>
        {activeCount > 0 && (
          <span
            aria-hidden="true"
            className="bg-primary text-text-on-primary inline-flex min-w-4 items-center justify-center rounded-full px-1 text-[10px] font-medium tabular-nums"
          >
            {activeCount}
          </span>
        )}
        <ChevronDown aria-hidden="true" className="size-4 shrink-0 opacity-60" />
      </Button>
    );
  }

  return (
    <Button
      size="sm"
      variant="ghost"
      isDisabled={isDisabled}
      className={className}
      aria-label={accessibleName}
    >
      <span aria-hidden="true">{label}</span>
      {activeCount > 0 && (
        <span
          aria-hidden="true"
          className="bg-primary text-text-on-primary ml-1 inline-flex min-w-4 items-center justify-center rounded-full px-1 text-[10px] font-medium tabular-nums"
        >
          {activeCount}
        </span>
      )}
      <ChevronDown aria-hidden="true" className="ml-0.5 size-3.5" />
    </Button>
  );
}
