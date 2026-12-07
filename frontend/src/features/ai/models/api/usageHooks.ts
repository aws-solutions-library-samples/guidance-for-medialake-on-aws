/**
 * AI Model Usage Hooks
 */

import { useQuery } from '@tanstack/react-query';
import { api, unwrapResponse, type ApiResponse } from '@/shared/api';
import type {
  UsageResponse,
  UsageSummary,
  UsageFilters,
  CostResponse,
  CostGranularity,
} from '../types';
import { usageKeys } from './modelKeys';

export function useUsageSummary(filters?: UsageFilters) {
  return useQuery({
    queryKey: usageKeys.list(filters ?? {}),
    queryFn: async () => {
      const params = new URLSearchParams();
      if (filters?.period) params.set('period', filters.period);
      const qs = params.toString();
      const response = await api.get<ApiResponse<UsageResponse>>(
        `models/usage${qs ? `?${qs}` : ''}`
      );
      return unwrapResponse(response);
    },
    staleTime: 60 * 1000,
  });
}

/**
 * Durable cost aggregates (never-expiring monthly / bounded-TTL daily) from
 * `GET /models/usage/cost`. Unlike useUsageSummary (rolling ~7-day window),
 * this surfaces historical / monthly spend.
 */
export function useCostAggregates(granularity: CostGranularity = 'month') {
  return useQuery({
    queryKey: usageKeys.custom('cost', granularity),
    queryFn: async () => {
      const response = await api.get<ApiResponse<CostResponse>>(
        `models/usage/cost?granularity=${granularity}`
      );
      return unwrapResponse(response);
    },
    staleTime: 60 * 1000,
  });
}

export function useModelUsage(modelId: string | undefined) {
  return useQuery({
    queryKey: usageKeys.detail(modelId ?? ''),
    queryFn: async () => {
      return api.get<UsageSummary>(`models/usage/models/${modelId}`);
    },
    enabled: !!modelId,
    staleTime: 60 * 1000,
  });
}
