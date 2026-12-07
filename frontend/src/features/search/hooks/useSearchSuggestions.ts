/**
 * The search bar's suggestion data plane.
 *
 * Composes the user's server-side search history with the resolved profile's slash commands
 * into the sections `SearchSuggestionMenu` renders, and exposes the two history mutations the
 * popup needs.
 *
 * **Why a hook in `features/search` rather than logic in `SearchInput`.** The bar lives in
 * `shared/components/ui` and already reaches into `@/features/search`; wiring it to
 * `@/features/me` as well would give a shared component two feature dependencies. Composing
 * here keeps that at one and follows what `useSearchFeature` already does with
 * `useRecordSearchHistory`.
 *
 * **No request is issued while typing.** History comes from `useSearchHistory`, which is
 * already in the react-query cache with a 30s `staleTime` for the profile page, and matching
 * is in-memory (`../suggestions`). That is what keeps the popup inside any perceived-latency
 * budget and, more importantly, keeps it from ever delaying or intercepting raw typing — most
 * queries are typed straight through and never touch the list.
 *
 * `enabled` gates the fetch on the popup actually being open, so merely rendering the top bar
 * on every page does not pull history for a user who never focuses the search box.
 */

import { useMemo } from 'react';
import {
  useClearSearchHistory,
  useDeleteSearchHistoryEntry,
  useSearchHistory,
} from '@/features/me/api/searchStateHooks';
import { parseCommandToken } from '../components/inline-commands';
import {
  buildSuggestions,
  flattenSections,
  type HistoryLike,
  type SuggestionSection,
} from '../suggestions';
import type { SearchInlineCommand } from '../types';

/**
 * History page size to consider.
 *
 * Larger than the five rows shown because rows are aggregated by distinct query and then
 * filtered by prefix: a page of 5 raw entries could easily be one repeated search, leaving
 * nothing to complete against.
 */
const HISTORY_WINDOW = 50;

export interface UseSearchSuggestionsArgs {
  /** Current input text, untrimmed — a trailing space is meaningful to the command parser. */
  query: string;
  /** Commands the resolved profile offers, from `useSearchCapabilities`. */
  commands?: SearchInlineCommand[];
  /**
   * Value sections for an active `@` token, from `useValueTokens` + `valueRows`.
   *
   * Passed in rather than fetched here so this hook stays request-free for the common case:
   * the value path is the only one that touches the network, and keeping it at the call site
   * makes that visible instead of hidden behind a name that says "suggestions".
   */
  valueSections?: SuggestionSection[];
  /** Fetch history only once the popup can be seen. */
  enabled: boolean;
}

export function useSearchSuggestions({
  query,
  commands,
  valueSections,
  enabled,
}: UseSearchSuggestionsArgs) {
  const hasValueSections = (valueSections?.length ?? 0) > 0;
  // History is not needed while an `@` token owns the popup, and a token typed on a fresh page
  // load should not be the thing that pulls a history page.
  const history = useSearchHistory(HISTORY_WINDOW, { enabled: enabled && !hasValueSections });
  const removeEntry = useDeleteSearchHistoryEntry();
  const clearAll = useClearSearchHistory();

  const entries: HistoryLike[] = useMemo(() => history.data ?? [], [history.data]);

  const sections = useMemo(
    () => buildSuggestions({ query, history: entries, commands, valueSections }),
    [query, entries, commands, valueSections]
  );

  const rows = useMemo(() => flattenSections(sections), [sections]);

  // Non-null only when the user typed a `/token` the profile matched nothing for, so the
  // popup can say so instead of rendering an empty box that reads as loading.
  const token = parseCommandToken(query);
  const unmatchedCommandToken = token !== null && rows.length === 0 ? token : null;

  return {
    sections,
    rows,
    unmatchedCommandToken,
    /** Delete one entry. Failures are non-fatal — see `searchStateHooks`. */
    removeRecent: (historyId: string) => removeEntry.mutate({ historyId }),
    clearRecent: () => clearAll.mutate(),
    /** True when history is present, so the popup can offer the clear-all action. */
    hasHistory: entries.length > 0,
  };
}
