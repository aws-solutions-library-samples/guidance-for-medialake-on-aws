/**
 * `GET connectors/{id}/stats`: what a connector's worker says about its own state, for a
 * connector whose version declares `stats`. The body is the worker's JSON, passed through
 * by the platform; the type's own page reads it.
 *
 * Kept apart from `./index` so a module that mocks the connector hooks wholesale does
 * not take it down with it.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import { logger } from '@/utils/logger';

/** How often the numbers are read again while the page is open. */
export const CONNECTOR_STATS_POLL_MS = 30_000;

export const connectorStatsKeys = {
  detail: (connectorId: string) => ['connectors', 'stats', connectorId] as const,
};

export function useConnectorStats(connectorId: string | undefined) {
  return useQuery({
    queryKey: connectorStatsKeys.detail(connectorId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<unknown>>(
        `connectors/${encodeURIComponent(connectorId ?? '')}/stats`
      );
      return response.data;
    },
    enabled: !!connectorId,
    staleTime: 15 * 1000,
    refetchInterval: CONNECTOR_STATS_POLL_MS,
    retry: false,
  });
}

/** What a retry of the given-up asset updates answers: how many were queued, and whether more remain. */
export interface AssetUpdateRetryResult {
  requeued: number;
  more: boolean;
}

/**
 * Ask the connector's worker to queue its given-up asset updates again
 * (`POST connectors/{id}/asset-updates/retry`). The worker queues a bounded number a call;
 * `more` says to run it again. The stats are read again afterwards, so the count follows.
 */
export function useRetryAssetUpdates(connectorId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (): Promise<AssetUpdateRetryResult> => {
      const response = await api.post<ApiResponse<{ requeued?: unknown; more?: unknown }>>(
        `connectors/${encodeURIComponent(connectorId)}/asset-updates/retry`
      );
      const data = response.data;
      return {
        requeued: typeof data?.requeued === 'number' ? data.requeued : 0,
        more: data?.more === true,
      };
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: connectorStatsKeys.detail(connectorId) });
    },
    onError: (error) => logger.error('[useRetryAssetUpdates] Failed', { connectorId, error }),
  });
}
