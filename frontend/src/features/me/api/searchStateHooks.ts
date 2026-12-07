/**
 * Search state hooks — history and saved searches (plan C.8).
 *
 * These live in `features/me` rather than `features/search` because the data is
 * per-user state owned by the Me service, and the search page is only one of its
 * consumers (the profile page renders history and saved searches too).
 *
 * History is server-owned. The frontend previously kept a client-only
 * `recentSearches` array in the search store that no component ever read — this
 * replaces it with real persistence, so history survives a new device or a
 * cleared browser.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, ApiError, savedSearchKeys, searchHistoryKeys } from '@/shared/api';
import type { ApiListResponse, ApiResponse } from '@/shared/api/types';
import { logger } from '@/utils/logger';
import type {
  CreateSavedSearchRequest,
  RecordSearchHistoryRequest,
  SavedSearch,
  SearchHistoryEntry,
} from '../types/me.types';

// History

/**
 * The caller's search history, newest first.
 *
 * `enabled` exists for the search bar's suggestion popup: the bar renders in the top bar on
 * every authenticated page, so fetching history unconditionally would pull it for users who
 * never focus the search box. Gating on "the popup can be seen" keeps it to the users who
 * will read it, and the 30s `staleTime` means the profile page and the popup share one fetch.
 */
export function useSearchHistory(pageSize = 25, options?: { enabled?: boolean }) {
  return useQuery<SearchHistoryEntry[], ApiError>({
    queryKey: searchHistoryKeys.list({ pageSize }),
    queryFn: async () => {
      const response = await api.get<ApiListResponse<SearchHistoryEntry>>(
        `me/search/history?pageSize=${pageSize}`
      );
      return response.data.items;
    },
    staleTime: 30 * 1000,
    enabled: options?.enabled ?? true,
  });
}

/**
 * Record an executed search.
 *
 * Deliberately does NOT invalidate the history list on success. This fires on
 * every search, and refetching history mid-search would add a request to the
 * critical path for a panel the user probably is not looking at. The profile page
 * refetches on mount, which is when history is actually read.
 */
export function useRecordSearchHistory() {
  return useMutation<SearchHistoryEntry, ApiError, RecordSearchHistoryRequest>({
    mutationFn: async (data) => {
      const response = await api.post<ApiResponse<SearchHistoryEntry>>('me/search/history', data);
      return response.data;
    },
    // A failed history write must never surface to the user or block a search —
    // the search itself already succeeded.
    onError: (error) => logger.info('Recording search history failed', { error }),
  });
}

/** Delete one history entry. */
export function useDeleteSearchHistoryEntry() {
  const queryClient = useQueryClient();

  return useMutation<void, ApiError, { historyId: string }>({
    mutationFn: async ({ historyId }) => {
      await api.delete(`me/search/history/${historyId}`);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: searchHistoryKeys.all });
    },
    onError: (error) => logger.error('Deleting a search history entry failed', { error }),
  });
}

/** Clear the caller's entire search history. */
export function useClearSearchHistory() {
  const queryClient = useQueryClient();

  return useMutation<void, ApiError, void>({
    mutationFn: async () => {
      await api.delete('me/search/history');
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: searchHistoryKeys.all });
    },
    onError: (error) => logger.error('Clearing search history failed', { error }),
  });
}

// Saved searches

/** The caller's saved searches. */
export function useSavedSearches(pageSize = 50) {
  return useQuery<SavedSearch[], ApiError>({
    queryKey: savedSearchKeys.list({ pageSize }),
    queryFn: async () => {
      const response = await api.get<ApiListResponse<SavedSearch>>(
        `me/saved-searches?pageSize=${pageSize}`
      );
      return response.data.items;
    },
    staleTime: 60 * 1000,
  });
}

/** Create a saved search. */
export function useCreateSavedSearch() {
  const queryClient = useQueryClient();

  return useMutation<SavedSearch, ApiError, CreateSavedSearchRequest>({
    mutationFn: async (data) => {
      const response = await api.post<ApiResponse<SavedSearch>>('me/saved-searches', data);
      return response.data;
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: savedSearchKeys.all });
    },
    onError: (error) => logger.error('Creating a saved search failed', { error }),
  });
}

/** Delete a saved search. */
export function useDeleteSavedSearch() {
  const queryClient = useQueryClient();

  return useMutation<void, ApiError, { savedSearchId: string }>({
    mutationFn: async ({ savedSearchId }) => {
      await api.delete(`me/saved-searches/${savedSearchId}`);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: savedSearchKeys.all });
    },
    onError: (error) => logger.error('Deleting a saved search failed', { error }),
  });
}
