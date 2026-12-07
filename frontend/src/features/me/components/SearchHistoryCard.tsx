/**
 * Search history + saved searches on the profile page (plan C.8).
 *
 * Both lists are server-owned per-user state. History replaces a client-only
 * `recentSearches` array that no component ever read, so this is the first place
 * a user can actually see and manage what they searched for.
 *
 * Each entry is a link back into `/search`, carrying the query AND the profile it
 * ran under — re-running from history under a different profile would silently
 * produce different results.
 */

import { useState } from 'react';
import { motion } from 'framer-motion';
import clsx from 'clsx';
import { Bookmark, History, Trash2, X } from 'lucide-react';
import { Link } from '@tanstack/react-router';

import { useI18n } from '@/i18n';
import { Button, Skeleton } from '@/config/design-system';
import { surfaceClasses } from '@/config/surface';
import { formatDateTime } from '@/shared/utils/format';

import {
  useClearSearchHistory,
  useDeleteSavedSearch,
  useDeleteSearchHistoryEntry,
  useSavedSearches,
  useSearchHistory,
} from '../api/searchStateHooks';
import { buildSearchHref } from '@/features/search/url-state';
import type { SavedSearch, SearchHistoryEntry } from '../types/me.types';

/**
 * Rebuild the search address for an entry, including its FILTERS.
 *
 * Both lists persist `{query, profileId, filters}` server-side, and this used to build
 * `?q=…&profileId=…` — so the filters were dropped on replay and `profileId` was stripped
 * by the route schema, which did not accept it. A saved search could therefore never be
 * re-opened as saved.
 *
 * `buildSearchHref` is shared with the route's address contract (`features/search/url-state`)
 * so a history row and a saved search cannot disagree about what "open this again" means,
 * and neither has to know how facets are encoded.
 *
 * `filters` is typed `Record<string, unknown>` on the wire because the server stores
 * whatever the client sent; the narrowing happens in one place here rather than at each
 * call site.
 */
function searchHref(entry: {
  query: string;
  profileId?: string | null;
  filters?: Record<string, unknown>;
}) {
  const filters = entry.filters as
    | {
        values?: Record<string, string[]>;
        ranges?: Record<string, { gte?: string; lte?: string; min?: string; max?: string }>;
      }
    | undefined;
  return buildSearchHref({ query: entry.query, profileId: entry.profileId, filters });
}

function HistoryRow({
  entry,
  onDelete,
  isDeleting,
  removeLabel,
}: {
  entry: SearchHistoryEntry;
  onDelete: (historyId: string) => void;
  isDeleting: boolean;
  removeLabel: string;
}) {
  const { t } = useI18n('search');
  return (
    <li
      className="flex items-center gap-2 rounded-lg px-2 py-1.5 hover:bg-surface/40"
      data-testid={`search-history-${entry.historyId}`}
    >
      <Link
        {...searchHref(entry)}
        className="min-w-0 flex-1 text-left"
        data-testid={`search-history-link-${entry.historyId}`}
      >
        <span className="block truncate text-sm text-text">{entry.query}</span>
        <span className="block text-xs text-text-tertiary">
          {/* ISO-8601 UTC from the server, formatted into the viewer's locale and
              timezone here — the server never pre-formats a date. */}
          {formatDateTime(entry.executedAt)}
          {entry.resultCount != null
            ? ` · ${t('HISTORY.RESULT_COUNT', { count: entry.resultCount })}`
            : ''}
        </span>
      </Link>
      <Button
        size="sm"
        variant="ghost"
        isDisabled={isDeleting}
        onPress={() => onDelete(entry.historyId)}
        aria-label={removeLabel}
        data-testid={`search-history-delete-${entry.historyId}`}
      >
        <X className="h-3.5 w-3.5" />
      </Button>
    </li>
  );
}

function SavedRow({
  saved,
  onDelete,
  isDeleting,
  removeLabel,
}: {
  saved: SavedSearch;
  onDelete: (savedSearchId: string) => void;
  isDeleting: boolean;
  removeLabel: string;
}) {
  return (
    <li
      className="flex items-center gap-2 rounded-lg px-2 py-1.5 hover:bg-surface/40"
      data-testid={`saved-search-${saved.savedSearchId}`}
    >
      <Link
        {...searchHref(saved)}
        className="min-w-0 flex-1 text-left"
        data-testid={`saved-search-link-${saved.savedSearchId}`}
      >
        <span className="block truncate text-sm text-text">{saved.name}</span>
        <span className="block truncate text-xs text-text-tertiary">{saved.query}</span>
      </Link>
      <Button
        size="sm"
        variant="ghost"
        isDisabled={isDeleting}
        onPress={() => onDelete(saved.savedSearchId)}
        aria-label={removeLabel}
        data-testid={`saved-search-delete-${saved.savedSearchId}`}
      >
        <X className="h-3.5 w-3.5" />
      </Button>
    </li>
  );
}

export function SearchHistoryCard() {
  const { t } = useI18n('search');
  const {
    data: history,
    isLoading: historyLoading,
    isError: historyError,
    refetch: refetchHistory,
  } = useSearchHistory(10);
  const {
    data: saved,
    isLoading: savedLoading,
    isError: savedError,
    refetch: refetchSaved,
  } = useSavedSearches(10);
  const deleteEntry = useDeleteSearchHistoryEntry();
  const clearHistory = useClearSearchHistory();
  const deleteSaved = useDeleteSavedSearch();
  const [confirmClear, setConfirmClear] = useState(false);

  const isLoading = historyLoading || savedLoading;
  // A failed request leaves `data` undefined, which the list branches below render as
  // "no history" and "no saved searches" — a Me service outage presented as a user
  // with an empty history, offering no way to retry and no hint that anything broke.
  const isError = historyError || savedError;

  if (isLoading) {
    return (
      <div
        className={clsx(surfaceClasses('card'), 'p-6')}
        role="region"
        aria-label={t('RECENT.TITLE')}
      >
        <Skeleton className="mb-4 h-6 w-40 rounded-lg" />
        <div className="space-y-2">
          {[1, 2, 3].map((i) => (
            <Skeleton key={i} className="h-9 rounded-lg" />
          ))}
        </div>
      </div>
    );
  }

  if (isError) {
    return (
      <div
        className={clsx(surfaceClasses('card'), 'p-6')}
        role="region"
        aria-label={t('RECENT.TITLE')}
        data-testid="search-history-error"
      >
        <div className="mb-3 flex items-center gap-2">
          <History className="h-4 w-4 text-primary" />
          <h3 className="text-sm font-semibold text-text">{t('RECENT.TITLE')}</h3>
        </div>
        <p className="mb-3 text-sm text-text-secondary">{t('HISTORY.LOAD_FAILED')}</p>
        <Button
          size="sm"
          variant="secondary"
          onPress={() => {
            void refetchHistory();
            void refetchSaved();
          }}
        >
          {t('HISTORY.RETRY')}
        </Button>
      </div>
    );
  }

  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3, delay: 0.35 }}
      className={clsx(surfaceClasses('card'), 'p-6')}
      role="region"
      aria-label={t('RECENT.TITLE')}
      data-testid="search-history-card"
    >
      <div className="mb-4 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <History className="h-5 w-5 text-primary" />
          <h2 className="text-lg font-semibold text-text">{t('RECENT.TITLE')}</h2>
        </div>
        {history && history.length > 0 ? (
          confirmClear ? (
            <div className="flex items-center gap-1">
              <Button
                size="sm"
                variant="secondary"
                onPress={() => setConfirmClear(false)}
                data-testid="search-history-clear-cancel"
              >
                {t('HISTORY.CANCEL')}
              </Button>
              <Button
                size="sm"
                variant="danger"
                isDisabled={clearHistory.isPending}
                onPress={() => {
                  clearHistory.mutate(undefined, { onSettled: () => setConfirmClear(false) });
                }}
                data-testid="search-history-clear-confirm"
              >
                {t('HISTORY.CONFIRM_CLEAR')}
              </Button>
            </div>
          ) : (
            // Clearing history is irreversible, so it confirms first.
            <Button
              size="sm"
              variant="ghost"
              onPress={() => setConfirmClear(true)}
              data-testid="search-history-clear"
            >
              <Trash2 className="mr-1 h-3.5 w-3.5" />
              {t('RECENT.CLEAR')}
            </Button>
          )
        ) : null}
      </div>

      {history && history.length > 0 ? (
        <ul className="space-y-0.5" data-testid="search-history-list">
          {history.map((entry) => (
            <HistoryRow
              key={entry.historyId}
              entry={entry}
              isDeleting={deleteEntry.isPending}
              removeLabel={t('HISTORY.REMOVE_ENTRY')}
              onDelete={(historyId) => deleteEntry.mutate({ historyId })}
            />
          ))}
        </ul>
      ) : (
        <p className="text-sm text-text-secondary" data-testid="search-history-empty">
          {t('HISTORY.EMPTY')}
        </p>
      )}

      <div className="mt-6 border-t border-border pt-4">
        <div className="mb-3 flex items-center gap-2">
          <Bookmark className="h-4 w-4 text-primary" />
          <h3 className="text-sm font-semibold text-text">{t('SAVED.TITLE')}</h3>
        </div>
        {saved && saved.length > 0 ? (
          <ul className="space-y-0.5" data-testid="saved-searches-list">
            {saved.map((item) => (
              <SavedRow
                key={item.savedSearchId}
                saved={item}
                isDeleting={deleteSaved.isPending}
                removeLabel={t('SAVED.DELETE')}
                onDelete={(savedSearchId) => deleteSaved.mutate({ savedSearchId })}
              />
            ))}
          </ul>
        ) : (
          <p className="text-sm text-text-secondary" data-testid="saved-searches-empty">
            {t('SAVED.EMPTY')}
          </p>
        )}
      </div>
    </motion.div>
  );
}
