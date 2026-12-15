/**
 * Sources API hooks — the watched sources of a connector whose version declares
 * `sources` (live-source connectors).
 *
 * Routes (connectors service):
 * - `GET    connectors/{id}/sources`                       watched sources + their state
 * - `PUT    connectors/{id}/sources/{sourceRef}`  `{label?}` watch (fires an observe)
 * - `DELETE connectors/{id}/sources/{sourceRef}`           stop watching (asset kept)
 * - `GET    connectors/{id}/sources/available?q&cursor&limit&parent` what could be watched
 *   (`parent`: the entries inside one parent, for a type whose worker lists a tree)
 *
 * Kept apart from `./index` on purpose: it imports nothing from there, so a module
 * that mocks the connector hooks wholesale does not take these down with it.
 */

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  api,
  ApiError,
  createQueryKeys,
  type ApiItemsResponse,
  type ApiResponse,
} from '@/shared/api';
import { logger } from '@/utils/logger';
import type {
  AvailableSourcesPage,
  ConnectorSettings,
  ConnectorSource,
  UnwatchSourceInput,
  WatchSourceInput,
} from '../types';

/** The connector caches (same keys as `connectorKeys` in `./index`). */
const connectorRootKeys = createQueryKeys('connectors');

export const connectorSourceKeys = {
  all: ['connectors', 'sources'] as const,
  list: (connectorId: string) => [...connectorSourceKeys.all, 'list', connectorId] as const,
  available: (connectorId: string, query: string, parent = '') =>
    [...connectorSourceKeys.all, 'available', connectorId, query, parent] as const,
};

/** How often the watched sources are re-read while any of them is still growing. */
export const SOURCES_POLL_MS = 15_000;

/** One page of the available-sources search. */
export const AVAILABLE_SOURCES_PAGE_SIZE = 50;

const sourcePath = (connectorId: string, sourceRef: string) =>
  `connectors/${encodeURIComponent(connectorId)}/sources/${encodeURIComponent(sourceRef)}`;

/**
 * Whether a watched source can still change on its own: live or stalled, or added and
 * not yet observed (its first observation is on its way). A complete source, and one
 * whose observation failed, waits for the next change the reader makes.
 */
export function isSourceGrowing(source: ConnectorSource): boolean {
  if (source.liveness === 'live' || source.liveness === 'stalled') return true;
  return !source.liveness && !source.observedAt && !source.error;
}

export interface UseConnectorSourcesOptions {
  /** Re-read every {@link SOURCES_POLL_MS} while any source is growing (default true). */
  poll?: boolean;
}

/** The connector's watched sources, each with its state. */
export function useConnectorSources(
  connectorId: string | undefined,
  { poll = true }: UseConnectorSourcesOptions = {}
) {
  return useQuery({
    queryKey: connectorSourceKeys.list(connectorId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<ConnectorSource>>(
        `connectors/${encodeURIComponent(connectorId as string)}/sources`
      );
      return response.data.items ?? [];
    },
    enabled: Boolean(connectorId),
    staleTime: 10 * 1000,
    refetchInterval: (query) =>
      poll && (query.state.data ?? []).some(isSourceGrowing) ? SOURCES_POLL_MS : false,
  });
}

/** Watch a source (`PUT`, idempotent): the connector observes it right away. */
export function useWatchSource() {
  const queryClient = useQueryClient();

  return useMutation<ConnectorSource, ApiError, WatchSourceInput>({
    mutationFn: async ({ connectorId, sourceRef, label, config }) => {
      try {
        const body: { label?: string; config?: ConnectorSettings } = {};
        if (label) body.label = label;
        if (config !== undefined) body.config = config;
        const response = await api.put<ApiResponse<ConnectorSource>>(
          sourcePath(connectorId, sourceRef),
          body
        );
        return response.data;
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
    },
    onSuccess: (_source, { connectorId }) => {
      queryClient.invalidateQueries({ queryKey: connectorSourceKeys.list(connectorId) });
      // Already-watched marks in the add dialog.
      queryClient.invalidateQueries({
        queryKey: [...connectorSourceKeys.all, 'available', connectorId],
      });
      queryClient.invalidateQueries({ queryKey: connectorRootKeys.detail(connectorId) });
    },
    onError: (error, { connectorId, sourceRef }) => {
      logger.error('[useWatchSource] Failed', {
        connectorId,
        sourceRef,
        code: error.code,
        correlationId: error.correlationId,
      });
    },
  });
}

/** Stop watching a source. Its asset is kept. */
export function useUnwatchSource() {
  const queryClient = useQueryClient();

  return useMutation<void, ApiError, UnwatchSourceInput, { previous?: ConnectorSource[] }>({
    mutationFn: async ({ connectorId, sourceRef }) => {
      try {
        await api.delete(sourcePath(connectorId, sourceRef));
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
    },
    // Gone from the list at once; put back if the server refuses.
    onMutate: async ({ connectorId, sourceRef }) => {
      const key = connectorSourceKeys.list(connectorId);
      await queryClient.cancelQueries({ queryKey: key });
      const previous = queryClient.getQueryData<ConnectorSource[]>(key);
      if (previous) {
        queryClient.setQueryData<ConnectorSource[]>(
          key,
          previous.filter((source) => source.sourceRef !== sourceRef)
        );
      }
      return { previous };
    },
    onError: (error, { connectorId, sourceRef }, context) => {
      if (context?.previous) {
        queryClient.setQueryData(connectorSourceKeys.list(connectorId), context.previous);
      }
      logger.error('[useUnwatchSource] Failed', {
        connectorId,
        sourceRef,
        code: error.code,
        correlationId: error.correlationId,
      });
    },
    onSettled: (_data, _error, { connectorId }) => {
      queryClient.invalidateQueries({ queryKey: connectorSourceKeys.list(connectorId) });
      queryClient.invalidateQueries({
        queryKey: [...connectorSourceKeys.all, 'available', connectorId],
      });
      queryClient.invalidateQueries({ queryKey: connectorRootKeys.detail(connectorId) });
    },
  });
}

/**
 * Search the sources the connector could watch, a page at a time (`cursor`). `query`
 * is sent as `q` when non-empty; callers debounce it.
 */
export function useAvailableSources(
  connectorId: string | undefined,
  query: string,
  { enabled = true, parent }: { enabled?: boolean; parent?: string } = {}
) {
  const q = query.trim();
  return useInfiniteQuery({
    queryKey: connectorSourceKeys.available(connectorId ?? '', q, parent ?? ''),
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }) => {
      const params = new URLSearchParams();
      if (q) params.set('q', q);
      if (parent) params.set('parent', parent);
      if (pageParam) params.set('cursor', pageParam);
      params.set('limit', String(AVAILABLE_SOURCES_PAGE_SIZE));
      const response = await api.get<ApiResponse<AvailableSourcesPage>>(
        `connectors/${encodeURIComponent(connectorId as string)}/sources/available?${params}`
      );
      return response.data;
    },
    getNextPageParam: (lastPage) => lastPage.nextCursor || undefined,
    enabled: Boolean(connectorId) && enabled,
    staleTime: 30 * 1000,
  });
}

export interface RepublishSourceInput {
  connectorId: string;
  sourceRef: string;
  /** Where to process again from: a media position, Unix-epoch nanoseconds (decimal). */
  since: string;
}

/**
 * "Process again from" (`POST connectors/{id}/sources/{ref}/republish {since}`): the worker
 * publishes the source's current head once more with `reprocess_from = since`, so the
 * TAMS pipelines rerun its ranges from there.
 * Synchronous: a refusal (nothing published yet, `since` after the head) is the answer.
 */
export function useRepublishSource() {
  return useMutation<unknown, ApiError, RepublishSourceInput>({
    mutationFn: async ({ connectorId, sourceRef, since }) => {
      try {
        const response = await api.post<ApiResponse<unknown>>(
          `${sourcePath(connectorId, sourceRef)}/republish`,
          { since }
        );
        return response.data;
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
    },
    onError: (error, { connectorId, sourceRef }) => {
      logger.error('[useRepublishSource] Failed', {
        connectorId,
        sourceRef,
        code: error.code,
        correlationId: error.correlationId,
      });
    },
  });
}

/**
 * Sync one watched source of a connector whose worker runs its own sync
 * (`POST connectors/{id}/sources/{sourceRef}/sync`). Answers `{syncId, sourceRef}`; a
 * connector already syncing answers 409.
 */
export function useTriggerSourceSync() {
  const queryClient = useQueryClient();

  return useMutation<
    { syncId: string; sourceRef?: string },
    ApiError,
    { connectorId: string; sourceRef: string }
  >({
    mutationFn: async ({ connectorId, sourceRef }) => {
      try {
        const response = await api.post<ApiResponse<{ syncId: string; sourceRef?: string }>>(
          `${sourcePath(connectorId, sourceRef)}/sync`
        );
        return response.data;
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
    },
    onSuccess: (_data, { connectorId }) => {
      queryClient.invalidateQueries({ queryKey: connectorRootKeys.detail(connectorId) });
      // The sync history (`connectorSyncKeys.history` in `./index`).
      queryClient.invalidateQueries({ queryKey: ['connectors', 'sync', 'history', connectorId] });
    },
    onError: (error, { connectorId, sourceRef }) => {
      logger.error('[useTriggerSourceSync] Failed', {
        connectorId,
        sourceRef,
        code: error.code,
        correlationId: error.correlationId,
      });
    },
  });
}
