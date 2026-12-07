/**
 * FilterGroupPopover — several low-traffic filter controls behind one trigger.
 *
 * The point of grouping is layout: a row of one-axis triggers wraps onto a second
 * line as soon as there are more than three or four, and a filter bar that reflows is
 * worse than a compact one. Grouping the axes an operator touches rarely keeps the
 * high-traffic ones (status, time) on the first row where they belong.
 *
 * This is NOT the collapsible "More filters" panel it replaces, and the difference is
 * the whole reason grouping is safe here:
 *
 * * The trigger carries the SUMMED active count across everything inside, so a
 *   filter set and forgotten still announces itself on a closed control. The old
 *   panel's trigger highlighted when the panel was OPEN — the inverse signal.
 * * Whatever is applied inside also appears as a chip outside, so the answer to
 *   "what is filtering this list" never lives only behind a closed control.
 * * It is a popover, so opening it overlays rather than reflowing the page.
 *
 * Children compose {@link FilterCheckboxList} and plain controls directly rather than
 * nesting {@link FilterMultiSelect}, because a popover inside a popover fights over
 * focus containment and dismiss.
 */

import { useI18n } from '@/i18n';
import { Popover } from '@/shared/components/ui/primitives';

import { FilterTrigger } from './FilterTrigger';

export interface FilterGroupPopoverProps {
  /** Trigger label, e.g. "More". */
  label: string;
  /**
   * Total selections held by every control inside. Drives the badge, so it MUST
   * count all of them — an undercount is how a grouped filter goes invisible.
   */
  activeCount: number;
  /** See {@link FilterTriggerProps.presentation}. */
  presentation?: 'inline' | 'field';
  /** Value summary for `field` presentation when nothing inside is selected. */
  emptyValueLabel?: string;
  children: React.ReactNode;
  className?: string;
  /**
   * Called when the panel is REVEALED. Same contract as
   * {@link FilterMultiSelectProps.onOpen}: the axes inside may be server-populated, and
   * opening is the only moment at which refreshing them is not disruptive.
   */
  onOpen?: () => void;
}

export function FilterGroupPopover({
  label,
  activeCount,
  presentation = 'inline',
  emptyValueLabel,
  children,
  className,
  onOpen,
}: FilterGroupPopoverProps) {
  const { t } = useI18n('common');

  return (
    <Popover
      aria-label={label}
      onOpenChange={(isOpen) => {
        if (isOpen) onOpen?.();
      }}
      trigger={
        <FilterTrigger
          label={label}
          activeCount={activeCount}
          presentation={presentation}
          // A group holds several axes, so there is no single value to name — the
          // count IS the summary.
          valueLabel={
            presentation === 'field'
              ? activeCount > 0
                ? t('FILTERS.SELECTED_COUNT', { amount: activeCount })
                : (emptyValueLabel ?? t('FILTERS.NONE_SELECTED'))
              : undefined
          }
          className={className}
        />
      }
    >
      {/* Sections are separated by rules rather than spacing alone: several axes in
          one panel need a visible boundary or the options read as one long list. */}
      <div className="divide-surface-border max-h-96 min-w-56 divide-y overflow-y-auto p-2">
        {children}
      </div>
    </Popover>
  );
}

/** One section inside a {@link FilterGroupPopover}. */
export function FilterGroupSection({ children }: { children: React.ReactNode }) {
  return <div className="py-2 first:pt-0 last:pb-0">{children}</div>;
}
