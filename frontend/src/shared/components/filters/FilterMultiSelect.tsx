/**
 * FilterMultiSelect — one filter axis as a count-badged popover multi-select.
 *
 * A composition of {@link FilterTrigger} and {@link FilterCheckboxList}: the trigger
 * stays visible and says how many values are selected, the options hide. That split
 * is the point — the control never collapses out of the layout, only its option list
 * does. A filter whose CONTROL disappears while it keeps narrowing the data is the
 * defect this pattern exists to avoid.
 *
 * For several low-traffic axes behind one button, compose the pieces directly into a
 * grouped panel instead of nesting these (see `FilterGroupPopover`) — a popover
 * inside a popover fights over focus containment and dismiss.
 */

import { useI18n } from '@/i18n';
import { Popover } from '@/shared/components/ui/primitives';

import { FilterCheckboxList, type FilterOption } from './FilterCheckboxList';
import { FilterTrigger } from './FilterTrigger';

export interface FilterMultiSelectProps {
  /** Axis label, used as the trigger text and the group's accessible name. */
  label: string;
  options: FilterOption[];
  /** Currently selected values. */
  value: string[];
  onChange: (values: string[]) => void;
  /** Shown in place of the options when the axis has none yet. */
  emptyLabel?: string;
  /** See {@link FilterTriggerProps.presentation}. */
  presentation?: 'inline' | 'field';
  /**
   * Value summary for `field` presentation when NOTHING is selected — the
   * domain's "no narrowing" phrase, e.g. "All statuses". Domain-specific, so the
   * caller owns the wording.
   */
  emptyValueLabel?: string;
  isDisabled?: boolean;
  className?: string;
  /**
   * Offer a search box inside the popover when the option list is long enough to
   * scroll. Forwarded to {@link FilterCheckboxList}, which owns the threshold.
   */
  searchable?: boolean;
  /** Placeholder for that search box. */
  searchPlaceholder?: string;
  /** Shown when the search matches nothing (distinct from "no options at all"). */
  noMatchesLabel?: string;
  /** Caveat under the options, e.g. that the source capped how many it returned. */
  hint?: string;
  /**
   * Called when the option list is REVEALED.
   *
   * For axes whose options come from a server facet: opening the panel is the moment
   * the list needs to be current, and it is the only moment at which refreshing it is
   * not disruptive — a refresh while the panel is already open moves options under the
   * pointer. The caller decides whether the data is actually stale enough to refetch.
   */
  onOpen?: () => void;
}

export function FilterMultiSelect({
  label,
  options,
  value,
  onChange,
  emptyLabel,
  presentation = 'inline',
  emptyValueLabel,
  isDisabled,
  className,
  searchable,
  searchPlaceholder,
  noMatchesLabel,
  hint,
  onOpen,
}: FilterMultiSelectProps) {
  const { t } = useI18n('common');

  // One selection reads better as the value itself than as "1 selected"; beyond that
  // the labels stop fitting, so fall back to a count.
  const selectedLabel = () => {
    if (value.length === 0) return emptyValueLabel ?? t('FILTERS.ANY');
    if (value.length === 1) {
      const only = options.find((o) => o.value === value[0]);
      return only?.label ?? value[0];
    }
    return t('FILTERS.SELECTED_COUNT', { amount: value.length });
  };

  return (
    <Popover
      aria-label={label}
      onOpenChange={(isOpen) => {
        if (isOpen) onOpen?.();
      }}
      trigger={
        <FilterTrigger
          label={label}
          activeCount={value.length}
          presentation={presentation}
          valueLabel={presentation === 'field' ? selectedLabel() : undefined}
          isDisabled={isDisabled}
          className={className}
        />
      }
    >
      <div className="max-h-72 min-w-52 overflow-y-auto p-2">
        <FilterCheckboxList
          label={label}
          options={options}
          value={value}
          onChange={onChange}
          emptyLabel={emptyLabel}
          searchable={searchable}
          searchPlaceholder={searchPlaceholder}
          noMatchesLabel={noMatchesLabel}
          hint={hint}
        />
      </div>
    </Popover>
  );
}
