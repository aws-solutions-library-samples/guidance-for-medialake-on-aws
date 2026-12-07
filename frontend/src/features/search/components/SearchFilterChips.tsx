/**
 * SearchFilterChips — what is currently narrowing the results, and how to undo it.
 *
 * The facet panel shows what COULD be filtered; it does not show what IS filtered once
 * you scroll past it or collapse it. Selections were only visible as ticked checkboxes
 * inside their own group, so a user seeing 3 results out of 40k had no single place to
 * read why — and `resetFilters` existed in the store with no caller at all, so there
 * was no way to clear them in one action.
 *
 * Labels come from the facet metadata the SERVER sent (`facets[fieldId].label`), never
 * from a local field-name map: facets are profile-driven, so any hardcoded label would
 * be wrong for the next tenant. Falling back to the raw field id is deliberate — an id
 * is honest about being unlabelled, whereas a prettified guess is not.
 */

import { memo, useMemo } from 'react';
import { X } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useEntityNames } from '../entityNames';
import { Button, Chip } from '@/shared/components/ui/primitives';
import type { FacetPresenceMode, SearchFacets } from '../types';
import { facetLabel, facetValueLabel } from './facet-labels';

export interface SearchFilterChipsProps {
  /** Server facet metadata, for human labels. */
  facets?: SearchFacets;
  facetValues: Record<string, string[]>;
  facetRanges: Record<string, { min?: string; max?: string }>;
  /** Remove one selected value from a multiselect facet. */
  onRemoveValue: (fieldId: string, value: string) => void;
  /** Clear a range facet's bounds. */
  onRemoveRange: (fieldId: string) => void;
  /** Presence filters (`exists` / `missing`), keyed by facet field id. */
  facetPresence?: Record<string, FacetPresenceMode>;
  /** Clear a field's presence filter. Absent renders no presence chips. */
  onRemovePresence?: (fieldId: string) => void;
  /**
   * The entity SELECTION: `#` tokens compiled from the query. A distinct chip
   * from a facet — `Entity: Dana Rivers` / `Type: Person` — because the profile, not the reader,
   * decides what it does to media. Removing one edits that token out of the query text.
   */
  entities?: { raw: string; entityId?: string; typeId?: string; label: string }[];
  onRemoveEntity?: (raw: string) => void;
  /**
   * What the resolved profile does with the selection on MEDIA. Under `none` the chips say so:
   * a selection that visibly narrows nothing would otherwise read as a broken filter.
   */
  entityAssetCombination?: 'and' | 'none';
  /** Human labels for entity type ids, from the tenant's type list. */
  entityTypeLabels?: Record<string, string>;
  /** Clear every structured filter (keeps the query text). */
  onClearAll: () => void;
  className?: string;
  /**
   * Overrides the region's accessible name.
   *
   * Defaults to "Active filters", which is only true of filters that are actually narrowing
   * results. The search bar shows STAGED ones, and two live regions announcing the same name for
   * two different sets is worse than one — a screen-reader user cannot tell which set changed.
   */
  ariaLabel?: string;
  /**
   * Short visible heading for the row.
   *
   * Worth the line when more than one of these is on screen: the bar's STAGED chips and the
   * header's APPLIED chips are the same component with the same styling, so without a word saying
   * which is which the only difference is where they happen to sit.
   */
  caption?: string;
  /**
   * Overrides the container's test id.
   *
   * More than one of these can be on screen at once — the results header and the zero state
   * both render the applied filters, and the search bar renders the STAGED ones — so a caller
   * showing a different set needs a name for it. Sharing one id made "how many chips are
   * there" unanswerable.
   */
  testId?: string;
}

export const SearchFilterChips = memo(function SearchFilterChips({
  facets,
  facetValues,
  facetRanges,
  facetPresence,
  onRemoveValue,
  onRemoveRange,
  onRemovePresence,
  entities,
  onRemoveEntity,
  entityAssetCombination,
  entityTypeLabels,
  onClearAll,
  className,
  ariaLabel,
  caption,
  testId = 'search-filter-chips',
}: SearchFilterChipsProps) {
  // `entities` and `assets` for the closed-vocabulary value labels (`facetValueLabel`).
  const { t } = useI18n(['search', 'common', 'entities', 'assets']);
  const entityNames = useEntityNames();

  // Same resolution order as the facet panel's heading, so a chip and the group it came
  // from always read the same name — including the translation lookup, or a chip would
  // show the backend's English label beside a translated heading.
  const labelFor = (fieldId: string) => facetLabel(fieldId, facets?.[fieldId]?.label, t);

  const valueChips = useMemo(
    () =>
      Object.entries(facetValues).flatMap(([fieldId, values]) =>
        (values ?? []).map((value) => ({ fieldId, value }))
      ),
    [facetValues]
  );

  const rangeChips = useMemo(
    () =>
      Object.entries(facetRanges)
        .filter(([, range]) => (range?.min ?? '') !== '' || (range?.max ?? '') !== '')
        .map(([fieldId, range]) => ({ fieldId, range })),
    [facetRanges]
  );

  const presenceChips = useMemo(
    () =>
      Object.entries(facetPresence ?? {})
        .filter(([, mode]) => mode === 'exists' || mode === 'missing')
        .map(([fieldId, mode]) => ({ fieldId, mode })),
    [facetPresence]
  );

  // Rendered only when there is a way to remove them. A chip with a × that does nothing is
  // worse than no chip: it says the filter is undoable here and it is not.
  const showPresence = presenceChips.length > 0 && !!onRemovePresence;
  const entityChips = onRemoveEntity ? (entities ?? []) : [];

  if (
    valueChips.length === 0 &&
    rangeChips.length === 0 &&
    !showPresence &&
    entityChips.length === 0
  ) {
    return null;
  }

  return (
    <div
      className={className}
      data-testid={testId}
      // A live region: filters are removed one chip at a time and the result count
      // changes underneath, so a screen-reader user needs the change announced.
      role="status"
      aria-label={ariaLabel ?? t('FILTERS.ACTIVE')}
    >
      {caption && (
        <div className="mb-1.5 text-xs font-medium text-[var(--color-text-tertiary)]">
          {caption}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2">
        {valueChips.map(({ fieldId, value }) => (
          <Chip
            key={`${fieldId}:${value}`}
            size="sm"
            variant="primary"
            data-testid={`search-filter-chip-${fieldId}-${value}`}
            onClose={() => onRemoveValue(fieldId, value)}
            // Names the chip it drops. `Chip` warns about this in its own prop docs: the default
            // leaves every close button called "Remove", so a screen-reader user hears a run of
            // indistinguishable buttons with no way to tell which filter each one clears — and
            // there can be a dozen of them across three lists on the results page.
            closeLabel={t('FILTERS.REMOVE_CHIP', {
              field: labelFor(fieldId),
              value: entityNames[value] ?? facetValueLabel(fieldId, value, t),
            })}
          >
            {/* field AND value: two facets can offer the same value (`status: active`
                and `lifecycle: active`), so the value alone is ambiguous. */}
            {t('FILTERS.CHIP', {
              field: labelFor(fieldId),
              value: entityNames[value] ?? facetValueLabel(fieldId, value, t),
            })}
          </Chip>
        ))}

        {rangeChips.map(({ fieldId, range }) => (
          <Chip
            key={fieldId}
            size="sm"
            variant="primary"
            data-testid={`search-filter-chip-${fieldId}`}
            onClose={() => onRemoveRange(fieldId)}
            closeLabel={t('FILTERS.REMOVE_CHIP_RANGE', { field: labelFor(fieldId) })}
          >
            {t('FILTERS.CHIP_RANGE', {
              field: labelFor(fieldId),
              // An open-ended bound reads as "≥ 5" / "≤ 9", not as a fake bound.
              min: range.min || t('FILTERS.UNBOUNDED'),
              max: range.max || t('FILTERS.UNBOUNDED'),
            })}
          </Chip>
        ))}

        {showPresence &&
          presenceChips.map(({ fieldId, mode }) => (
            <Chip
              key={`presence:${fieldId}`}
              size="sm"
              variant="primary"
              data-testid={`search-filter-chip-presence-${fieldId}`}
              onClose={() => onRemovePresence?.(fieldId)}
              closeLabel={t('FILTERS.REMOVE_CHIP_PRESENCE', { field: labelFor(fieldId) })}
            >
              {/* The MODE is spelled out, not implied: "Tags" alone would read as a value
                  filter, and "Tags: none" is the whole content of the filter. */}
              {t(mode === 'exists' ? 'FILTERS.CHIP_ANY' : 'FILTERS.CHIP_NONE', {
                field: labelFor(fieldId),
              })}
            </Chip>
          ))}

        {entityChips.map((token) => {
          // `Entity:` for a named entity, `Type:` for a whole type — never the facet's field
          // label, so a reader can tell a selection from a facet click at a glance.
          const isType = !token.entityId && !!token.typeId;
          const value = isType
            ? (entityTypeLabels?.[token.typeId ?? ''] ?? token.label)
            : (entityNames[token.entityId ?? ''] ?? token.label);
          const text = t(isType ? 'FILTERS.CHIP_ENTITY_TYPE' : 'FILTERS.CHIP_ENTITY', { value });
          return (
            <Chip
              key={`entity:${token.raw}`}
              size="sm"
              variant="accent"
              data-testid={`search-filter-chip-entity-${token.entityId ?? token.typeId}`}
              onClose={() => onRemoveEntity?.(token.raw)}
              closeLabel={t('FILTERS.REMOVE_CHIP_ENTITY', { value: text })}
            >
              {text}
            </Chip>
          );
        })}
        {entityChips.length > 0 && entityAssetCombination === 'none' && (
          <span
            className="text-xs text-[var(--color-text-tertiary)]"
            data-testid="search-filter-entities-not-narrowing"
          >
            {t('FILTERS.ENTITIES_NOT_NARROWING')}
          </span>
        )}

        <Button
          variant="ghost"
          size="sm"
          onPress={onClearAll}
          data-testid="search-filters-clear-all"
        >
          <X size={14} aria-hidden="true" className="mr-1" />
          {t('FILTERS.CLEAR_ALL')}
        </Button>
      </div>
    </div>
  );
});
