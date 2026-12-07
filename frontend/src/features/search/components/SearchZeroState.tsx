/**
 * SearchZeroState — what an empty result set says, and what it offers.
 *
 * The page used to say "No results found" on the blended path and nothing at all on the
 * asset-only one (`AssetShowcase`'s empty state is a browse-empty — "no assets yet" — which is
 * a different claim). Aggregated guidance puts abandonment after a zero-result page at roughly
 * 69%, so the dead end is the failure mode worth designing for.
 *
 * Composition and ordering live in `../zero-state`, so what is offered is decided by testable
 * rules rather than by JSX. This renders them and nothing more.
 *
 * The active-filter chips are the same `SearchFilterChips` component the results page uses,
 * not a copy: a chip labelled or behaving differently here would be a chip the user cannot
 * trace back to the control they set.
 */

import { RotateCcw, SearchX, SlidersHorizontal } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { SearchFilterChips } from './SearchFilterChips';
import type { ZeroStateModel } from '../zero-state';
import type { SearchFacets } from '../types';

export interface SearchZeroStateProps {
  model: ZeroStateModel;
  query: string;
  facets?: SearchFacets;
  facetValues: Record<string, string[]>;
  facetRanges: Record<string, { min?: string; max?: string }>;
  onRemoveValue: (field: string, value: string) => void;
  onRemoveRange: (field: string) => void;
  onClearFilters: () => void;
  /** Re-run with the terms OR-ed. Given the rewritten query, so the caller does not re-derive it. */
  onRelaxToAny: (query: string) => void;
  /** Focus the search bar, whose popup is where recent searches live. */
  onOpenRecent?: () => void;
  className?: string;
}

const CAUSE_TITLE: Record<ZeroStateModel['cause'], string> = {
  filters: 'ZERO.TITLE_FILTERS',
  degraded: 'ZERO.TITLE_DEGRADED',
  narrowQuery: 'ZERO.TITLE_NARROW',
  noMatch: 'ZERO.TITLE_NO_MATCH',
  emptyLibrary: 'ZERO.TITLE_EMPTY_LIBRARY',
};

const CAUSE_BODY: Record<ZeroStateModel['cause'], string> = {
  filters: 'ZERO.BODY_FILTERS',
  degraded: 'ZERO.BODY_DEGRADED',
  narrowQuery: 'ZERO.BODY_NARROW',
  noMatch: 'ZERO.BODY_NO_MATCH',
  emptyLibrary: 'ZERO.BODY_EMPTY_LIBRARY',
};

export function SearchZeroState({
  model,
  query,
  facets,
  facetValues,
  facetRanges,
  onRemoveValue,
  onRemoveRange,
  onClearFilters,
  onRelaxToAny,
  onOpenRecent,
  className,
}: SearchZeroStateProps) {
  const { t } = useI18n(['search', 'common']);
  const relax = model.actions.find((a) => a.kind === 'relaxToAny');
  const clear = model.actions.find((a) => a.kind === 'clearFilters');
  const recent = model.actions.some((a) => a.kind === 'recentSearches');

  return (
    <div
      className={clsx(
        'surface-backdrop surface-noise rounded-2xl border p-8',
        'border-[var(--surface-border)] bg-[var(--surface-bg)]',
        className
      )}
      data-testid="search-zero-state"
      data-cause={model.cause}
    >
      <div className="mx-auto flex max-w-xl flex-col items-center text-center">
        <SearchX className="mb-3 h-6 w-6 text-[var(--color-text-tertiary)]" aria-hidden="true" />
        <h2 className="text-lg text-[var(--color-text)]">
          {query ? t(CAUSE_TITLE[model.cause], { query }) : t(CAUSE_TITLE[model.cause])}
        </h2>
        <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
          {t(CAUSE_BODY[model.cause])}
        </p>

        {/* The server's own account of what it could not do, when it gave one. Shown before
            any suggestion of ours, because it is an answer rather than a guess. */}
        {model.explanations.length > 0 && (
          <ul
            className="mt-4 w-full space-y-1 text-left text-xs text-warning"
            data-testid="search-zero-state-explanations"
          >
            {model.explanations.map((text) => (
              <li key={text}>{text}</li>
            ))}
          </ul>
        )}

        {/* Filters first: the most common cause, and the only one undoable in one click. The
            chips are individually removable so narrowing can be relaxed one step at a time
            rather than only all-or-nothing. */}
        {clear && (
          <div className="mt-4 w-full" data-testid="search-zero-state-filters">
            <SearchFilterChips
              facets={facets}
              facetValues={facetValues}
              facetRanges={facetRanges}
              onRemoveValue={onRemoveValue}
              onRemoveRange={onRemoveRange}
              onClearAll={onClearFilters}
            />
          </div>
        )}

        <div className="mt-5 flex flex-wrap items-center justify-center gap-2">
          {clear && (
            <Button
              size="sm"
              variant="primary"
              onPress={onClearFilters}
              data-testid="search-zero-state-clear-filters"
            >
              <SlidersHorizontal className="h-3.5 w-3.5" aria-hidden="true" />
              {t('ZERO.ACTION_CLEAR_FILTERS', { count: clear.filterCount })}
            </Button>
          )}
          {relax && (
            <Button
              size="sm"
              variant={clear ? 'secondary' : 'primary'}
              onPress={() => onRelaxToAny(relax.query)}
              data-testid="search-zero-state-relax"
            >
              <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
              {t('ZERO.ACTION_MATCH_ANY')}
            </Button>
          )}
          {recent && onOpenRecent && (
            <Button
              size="sm"
              variant="ghost"
              onPress={onOpenRecent}
              data-testid="search-zero-state-recent"
            >
              {t('ZERO.ACTION_RECENT')}
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}
