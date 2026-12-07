/**
 * FilterCheckboxList — the option list for one filter axis, with no chrome.
 *
 * Split out of {@link FilterMultiSelect} so the same list can render either inside
 * its own popover (one axis, one trigger) or INLINE inside a grouped panel that
 * holds several axes. Nesting a popover inside a popover is fragile in RAC — focus
 * containment and dismiss both fight — so a grouped panel composes these directly
 * instead of nesting the trigger version.
 *
 * The accessibility decisions live here because they are about the options, not
 * about how the list is revealed:
 *
 * * A `CheckboxGroup` with an explicit accessible name, so options are announced
 *   inside "Status" rather than as a flat list of words.
 * * Where a count exists, value and count are ONE accessible name — "failed, 6" —
 *   not a label with a number floating beside it.
 * * Selection is owned by the group: RAC reads a child `Checkbox`'s state from group
 *   context, so a per-box `isSelected` is ignored and the control looks inert.
 * * The optional search box is named for its axis, since a grouped panel can hold
 *   several and three boxes all called "Search" are indistinguishable by ear.
 */

import { useMemo, useState } from 'react';
import clsx from 'clsx';

import { useI18n } from '@/i18n';
import { Checkbox, CheckboxGroup, Input } from '@/shared/components/ui/primitives';

/** One selectable option on the axis. */
export interface FilterOption {
  value: string;
  /** Display label. Defaults to `value`. */
  label?: string;
  /**
   * Occurrence count, when the source can supply one (a server facet).
   * Rendered verbatim and folded into the option's accessible name. Omit when
   * unknown — a guessed count is worse than none.
   */
  count?: number;
}

/**
 * Options above which a `searchable` axis actually renders its search box.
 *
 * The popover is `max-h-72` (288px) less its padding, and a checkbox row is ~32px, so
 * about eight rows fit before the list starts to scroll. Below that everything is on
 * screen and scanning beats typing, so the box would only cost a row of height; at or
 * above it a value can be scrolled out of sight, which is the point at which search
 * earns its space.
 *
 * This is why `searchable` means "this axis CAN grow long" rather than "always show a
 * box": the caller knows the shape of its data, the component knows how much of it
 * fits, and neither has to re-derive the other's half.
 */
const SEARCH_THRESHOLD = 9;

export interface FilterCheckboxListProps {
  /** Axis label. Used as the group's accessible name and its visible heading. */
  label: string;
  options: FilterOption[];
  value: string[];
  onChange: (values: string[]) => void;
  /**
   * Rendered in place of the options when the list is empty — e.g. "no values seen
   * yet" for an axis whose options are derived rather than fetched. Without it an
   * empty axis shows a blank space, which reads as broken.
   */
  emptyLabel?: string;
  /** Hide the visible heading (for a single-axis popover already named by its trigger). */
  hideHeading?: boolean;
  /**
   * Offer a search box when the option list is long enough to scroll
   * (see {@link SEARCH_THRESHOLD}). For axes whose value space is open-ended — the
   * pipelines that appear in execution history, say — where a flat list of tens of
   * checkboxes cannot be scanned.
   */
  searchable?: boolean;
  /** Placeholder for the search box. Falls back to a generic "Search" label. */
  searchPlaceholder?: string;
  /**
   * Rendered when a search matches nothing. Distinct from `emptyLabel` on purpose:
   * "no values on this axis" and "none of them match what you typed" are different
   * facts, and the second needs to point at the query rather than at the data.
   */
  noMatchesLabel?: string;
  /**
   * A caveat about the list itself, shown under the options — e.g. that the source
   * capped how many values it returned.
   *
   * Exists so a partial list can say it is partial. The search box filters only what
   * was returned, so on a truncated axis a value can be absent and unfindable, and
   * silence there reads as "that pipeline has never run".
   */
  hint?: string;
}

export function FilterCheckboxList({
  label,
  options,
  value,
  onChange,
  emptyLabel,
  hideHeading = false,
  searchable = false,
  searchPlaceholder,
  noMatchesLabel,
  hint,
}: FilterCheckboxListProps) {
  const { t } = useI18n('common');
  const [search, setSearch] = useState('');
  // Ties the hint to the group it qualifies. Derived from the axis label so several
  // lists in one grouped panel cannot collide on the same id.
  const hintId = `filter-hint-${label.replace(/\s+/g, '-').toLowerCase()}`;

  const showSearch = searchable && options.length >= SEARCH_THRESHOLD;

  const visibleOptions = useMemo(() => {
    const query = search.trim().toLowerCase();
    if (!showSearch || !query) return options;
    // Matches the label a user can actually see. Also matching the raw `value` would
    // let a pipeline surface on an id fragment nothing on screen contains, which reads
    // as an arbitrary result set.
    return options.filter((option) => (option.label ?? option.value).toLowerCase().includes(query));
  }, [options, search, showSearch]);

  if (options.length === 0) {
    return (
      <div>
        {!hideHeading && <FilterAxisHeading>{label}</FilterAxisHeading>}
        <p className="text-text-secondary p-1 text-xs">{emptyLabel ?? t('FILTERS.NO_OPTIONS')}</p>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-1.5">
      {!hideHeading && <FilterAxisHeading>{label}</FilterAxisHeading>}
      {showSearch && (
        <Input
          size="sm"
          type="search"
          // Named for its axis: several of these can sit in one grouped popover, and
          // "Search" alone would announce three identically-named boxes.
          aria-label={t('FILTERS.SEARCH_AXIS', { axis: label })}
          placeholder={searchPlaceholder ?? t('FILTERS.SEARCH_AXIS', { axis: label })}
          value={search}
          onChange={setSearch}
        />
      )}
      {visibleOptions.length === 0 ? (
        // Not `emptyLabel`: the axis HAS values, they just do not match the query.
        //
        // `role="status"` because this appears in response to typing in the box directly
        // above it. Without it the options silently vanish for a screen-reader user, who
        // gets no signal that their query matched nothing rather than that the control
        // broke.
        <p role="status" className="text-text-secondary p-1 text-xs">
          {noMatchesLabel ?? t('FILTERS.NO_MATCHES')}
        </p>
      ) : (
        /* Selections live in `value`, which is controlled by the caller, so narrowing
           what is RENDERED never drops one. A selection hidden by the current query is
           still applied, still counted on the trigger badge, and still removable from
           its chip.

           When there is a search box, the OPTIONS get their own bounded scroller so
           the box stays put while the list moves under it — otherwise it scrolls away
           with the options and you cannot correct a query without scrolling back up.
           `max-h-56` is chosen to sit inside `FilterMultiSelect`'s own `max-h-72`
           container once the heading, the box and the gaps are counted, so only ONE of
           the two ever actually scrolls. Pinning the box with `sticky` instead would
           mean painting an opaque strip over a translucent glass surface, which needs
           a background token this component has no business owning. */
        <CheckboxGroup
          aria-label={label}
          // The hint qualifies what this list can be trusted to contain (e.g. that the
          // source capped it), so it must reach a screen-reader user as part of the
          // group's description rather than only as text they may never reach.
          aria-describedby={hint ? hintId : undefined}
          value={value}
          onChange={onChange}
          className={clsx('gap-1.5', showSearch && 'max-h-56 overflow-y-auto')}
        >
          {visibleOptions.map((option) => {
            const optionLabel = option.label ?? option.value;
            return (
              <Checkbox
                key={option.value}
                value={option.value}
                // `amount`, not `count`: i18next treats a `count` interpolation variable
                // as a plural selector and would hunt for `OPTION_WITH_COUNT_one`/`_other`,
                // then fall back to rendering the raw key as the accessible name.
                aria-label={
                  option.count != null
                    ? t('FILTERS.OPTION_WITH_COUNT', { value: optionLabel, amount: option.count })
                    : optionLabel
                }
              >
                <span className="flex w-full items-center justify-between gap-3">
                  <span className="truncate" aria-hidden="true">
                    {optionLabel}
                  </span>
                  {option.count != null && (
                    <span
                      aria-hidden="true"
                      className="text-text-secondary text-[11px] tabular-nums"
                    >
                      {option.count}
                    </span>
                  )}
                </span>
              </Checkbox>
            );
          })}
        </CheckboxGroup>
      )}
      {hint && (
        // Not aria-hidden: it qualifies what the list can be trusted to contain, which
        // a screen-reader user needs as much as a sighted one. Referenced by the group's
        // `aria-describedby` above.
        <p
          id={hintId}
          className="text-text-secondary border-t border-[var(--surface-border)] p-1 pt-1.5 text-[11px]"
        >
          {hint}
        </p>
      )}
    </div>
  );
}

/** Shared axis heading, so a grouped panel's sections read consistently. */
export function FilterAxisHeading({ children }: { children: React.ReactNode }) {
  return (
    <span className="text-text-secondary text-[11px] font-semibold tracking-wide uppercase">
      {children}
    </span>
  );
}
