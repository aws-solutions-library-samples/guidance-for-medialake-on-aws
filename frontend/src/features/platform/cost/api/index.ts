/**
 * Cross-domain cost API hooks.
 *
 * **No polling, and a long stale time.** These are Athena queries over the cold
 * Iceberg tier: they take seconds and are billed per byte scanned. An interval
 * refetch would turn an idle open tab into a recurring Athena bill for data nobody
 * is reading. The breakdown is fetched on mount and when an operator changes the
 * window or presses refresh, and nothing else.
 *
 * Paths are prefix-relative (no leading slash) per the Ky `prefixUrl` convention.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api, type ApiResponse } from '@/shared/api';

import type { CostGroupBy, CrossDomainCostResponse, ReconciliationResponse } from '../types';

export const costKeys = {
  all: ['platform', 'cost'] as const,
  breakdown: (from: string, to: string, groupBy: CostGroupBy) =>
    [...costKeys.all, 'breakdown', from, to, groupBy] as const,
  reconciliation: () => [...costKeys.all, 'reconciliation'] as const,
};

/**
 * The conformed cross-domain breakdown for a bounded window.
 *
 * Both bounds are required by the backend — an omitted bound would mean scanning
 * all of history — so the hook stays disabled until it has them rather than firing
 * a request it knows will 4xx.
 */
export function useCrossDomainCost(from: string, to: string, groupBy: CostGroupBy) {
  return useQuery({
    queryKey: costKeys.breakdown(from, to, groupBy),
    queryFn: async () => {
      const params = new URLSearchParams({ from, to, groupBy });
      const response = await api.get<ApiResponse<CrossDomainCostResponse>>(
        `platform/cost?${params.toString()}`
      );
      return response.data;
    },
    enabled: Boolean(from && to),
    // An Athena scan is expensive enough that re-running it for a remount is worse
    // than showing a figure a few minutes old.
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
}

/**
 * The reconciler's latest verdict.
 *
 * Cheap (a CloudWatch metric read), so this one may refresh more freely than the
 * breakdown — but still not on an interval, because the reconciler only runs every
 * few hours and a faster refresh could not surface anything new.
 */
export function useCostReconciliation() {
  return useQuery({
    queryKey: costKeys.reconciliation(),
    queryFn: async () => {
      const response = await api.get<ApiResponse<ReconciliationResponse>>(
        'platform/cost/reconciliation'
      );
      return response.data;
    },
    staleTime: 60 * 1000,
    retry: false,
  });
}

/**
 * Run the reconciler NOW rather than waiting for the schedule.
 *
 * The API answers 202 and the run continues asynchronously, so success here means
 * "started", not "reconciled". The verdict is published as a CloudWatch metric a
 * minute or two later, so this re-reads the verdict a few times after starting
 * instead of invalidating once against a value that cannot have changed yet.
 *
 * Safe to expose as a button: the reconciler writes nothing (its outputs are a
 * metric and a log line), so an extra run cannot double-count or corrupt anything.
 * It does bill one Cost Explorer request per run, which is why the caller keeps the
 * button disabled while this is pending.
 */
export function useRunCostReconciliation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const response = await api.post<ApiResponse<{ status: string; message: string }>>(
        'platform/cost/reconciliation'
      );
      return response.data;
    },
    onSuccess: () => {
      // Re-read the verdict on a short, BOUNDED schedule. The run takes seconds
      // to a couple of minutes; a single immediate invalidate would just re-fetch
      // the same "no data" and look like the button did nothing.
      const delaysMs = [5_000, 15_000, 30_000, 60_000];
      for (const delay of delaysMs) {
        setTimeout(() => {
          void queryClient.invalidateQueries({ queryKey: costKeys.reconciliation() });
        }, delay);
      }
    },
  });
}
