import { displayQuery, useEntityNames } from '@/features/search/entityNames';
import { useSearchQuery } from '@/features/search/store/searchStore';
import {
  SearchResultsSummary,
  SearchRationale,
  SearchRationaleModal,
  hasSearchRationale,
} from '@/features/search/components';
import type { SearchCounts, SearchMergeReport, SearchPlan } from '@/features/search/types';
import { clsx } from 'clsx';
import { useState, type ReactNode } from 'react';
import { useI18n } from '@/i18n';

export interface ResultsHeaderProps {
  className?: string;
  /**
   * The search failed. The counts line would otherwise keep saying "Searching…" beside
   * the error, as if the request were still in flight.
   */
  failed?: boolean;
  counts?: SearchCounts;
  merge?: SearchMergeReport;
  /** Rows on the page — the summary's fallback when per-kind counts are unavailable. */
  rowCount?: number;
  /** The explainable plan, for the rationale beneath the counts. */
  plan?: SearchPlan;
  /** Query to display. Falls back to the search store's current query. */
  query?: string;
  /**
   * The results toolbar (Save Search, Fields, Relevance, Appearance).
   *
   * Passed straight to `SearchRationale`, which lays it out on the same row as
   * "Weighted for this query" — see the note there on why it must survive a search with
   * no rationale to show.
   */
  actions?: ReactNode;
  /**
   * Left-aligned lead control (the profile selector). Passed straight through to
   * `SearchRationale`, which renders it at the top of the left column.
   */
  leadingActions?: ReactNode;
  /**
   * One short line under the counts about what the search COVERED — "No entities match
   * this search", or "Showing entities only". Rendered inside the live region beside the
   * counts, because it is a fact about the results a screen reader should hear with them.
   */
  summaryNote?: ReactNode;
  /**
   * Hide the asset counts line. Under the `entities` scope no assets are on the page, and
   * "0 assets · 0 moments" over a grid of people would describe a page that is not there.
   * The `summaryNote` carries the entity count instead.
   */
  hideCounts?: boolean;
}

/**
 * Results heading: the query, and the per-kind counts beneath it.
 *
 * A `ConfidenceFilter` used to sit at the right of this row. It was removed rather
 * than wired up: its selection lived in local state and reached neither the request
 * nor the rows, so choosing a confidence level changed nothing while looking like a
 * filter. Confidence IS filterable — it is a facet-eligible field on the transcript
 * schema — but it belongs in the facet panel with every other field, where the
 * filter is applied server-side and the counts and pagination stay consistent with
 * it. A second, parallel filter UI in the header could not offer that.
 */
export function ResultsHeader({
  className,
  failed = false,
  counts,
  merge,
  rowCount,
  plan,
  query: queryProp,
  actions,
  leadingActions,
  summaryNote,
  hideCounts = false,
}: ResultsHeaderProps) {
  const { t } = useI18n(['search']);
  const entityNames = useEntityNames();
  const storeQuery = useSearchQuery();
  const searchQuery = queryProp ?? storeQuery;
  const [detailOpen, setDetailOpen] = useState(false);
  // Keyword searches have no ranking story, so they get no button and no modal. Same
  // predicate `SearchRationale` uses for its summary, so the two never disagree.
  const explainable = hasSearchRationale(plan);

  return (
    <div
      className={clsx(
        'flex items-start justify-between gap-4 px-2 sm:px-3 md:px-4 py-4',
        'animate-fade-in',
        className
      )}
    >
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        {/* The live region is scoped to the TITLE AND COUNTS, deliberately not to the whole
            header.

            It used to wrap this entire block. Adding the rationale beneath meant a screen
            reader would announce the weight split, the model's reasoning sentence and —
            on expand, since `aria-live` fires on any mutation inside the region — the full
            detail panel, every time a search settled. A live region is for the short fact
            that changed; the rationale is a thing you go and read, and it sits outside. */}
        <div role="status" aria-live="polite" aria-atomic="true" className="flex flex-col gap-1">
          <h1
            className={clsx('truncate text-xl sm:text-2xl md:text-3xl font-semibold', 'text-text')}
          >
            {searchQuery
              ? t('RESULTS.TITLE_FOR_QUERY', { query: displayQuery(searchQuery, entityNames) })
              : t('RESULTS.TITLE')}
          </h1>
          {/* The counts and the "why" on ONE line: the question lands the moment the reader
              sees how many results came back, so the button belongs beside that number rather
              than below the weight strip where it used to sit. */}
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
            {!hideCounts && (
              <SearchResultsSummary
                counts={counts}
                merge={merge}
                rowCount={rowCount}
                failed={failed}
              />
            )}
            {summaryNote && (
              <span className="text-sm text-text-secondary" data-testid="search-summary-note">
                {summaryNote}
              </span>
            )}
            {explainable && (
              <button
                type="button"
                onClick={() => setDetailOpen(true)}
                // A dialog, so `aria-haspopup` rather than the `aria-expanded`/`aria-controls`
                // pair this carried as an inline disclosure: the panel is no longer a sibling
                // region in the DOM for a screen reader to be pointed at.
                aria-haspopup="dialog"
                className="inline-flex w-fit items-center text-xs text-primary hover:underline"
                data-testid="search-rationale-toggle"
              >
                {t('RATIONALE.SHOW')}
              </button>
            )}
          </div>
        </div>
        <SearchRationale
          plan={plan}
          merge={merge}
          actions={actions}
          leadingActions={leadingActions}
        />
        {/* Rendered outside the live region: a dialog opening is not a fact that changed
            about the results, and `aria-live` fires on any mutation inside its region. */}
        <SearchRationaleModal
          isOpen={detailOpen}
          onClose={() => setDetailOpen(false)}
          plan={plan}
          merge={merge}
        />
      </div>
    </div>
  );
}
