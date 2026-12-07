/**
 * Duplicate Review API hooks.
 *
 * Reads the tenant-isolated duplicate-review store and resolves a candidate through the
 * audited resolution API. Distinct from the DLQ Human Review surface.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, type ApiListResponse, type ApiResponse } from '@/shared/api';
import { logger } from '@/utils/logger';
import type {
  DuplicateReviewCandidate,
  ResolveDuplicateInput,
  ResolveDuplicateResult,
} from './types';

export type DuplicateReviewListStatus = 'pending' | 'all';

export const duplicateReviewKeys = {
  all: ['duplicate-review'] as const,
  list: (status: DuplicateReviewListStatus) =>
    [...duplicateReviewKeys.all, 'list', status] as const,
  detail: (candidateId: string) => [...duplicateReviewKeys.all, 'detail', candidateId] as const,
};

/** List the tenant's duplicate-review candidates (default: pending only). */
export function useDuplicateReviewList(status: DuplicateReviewListStatus = 'pending') {
  return useQuery({
    queryKey: duplicateReviewKeys.list(status),
    queryFn: async () => {
      const response = await api.get<ApiListResponse<DuplicateReviewCandidate>>(
        `assets/duplicate-review?status=${status}`
      );
      return response.data.items;
    },
    staleTime: 30 * 1000,
  });
}

/** Fetch one candidate for the side-by-side review surface. */
export function useDuplicateReviewDetail(candidateId: string | undefined) {
  return useQuery({
    queryKey: duplicateReviewKeys.detail(candidateId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<DuplicateReviewCandidate>>(
        `assets/duplicate-review/${candidateId}`
      );
      return response.data;
    },
    enabled: !!candidateId,
  });
}

/** Resolve a candidate through the audited resolution API. */
export function useResolveDuplicateReview() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ candidateId, action, reason }: ResolveDuplicateInput) => {
      logger.debug('[useResolveDuplicateReview] Resolving', { candidateId, action });
      const response = await api.post<ApiResponse<ResolveDuplicateResult>>(
        `assets/duplicate-review/${candidateId}/resolve`,
        { action, reason }
      );
      return response.data;
    },
    onSuccess: (data) => {
      logger.info('[useResolveDuplicateReview] Resolved', {
        candidateId: data.candidateId,
        resolution: data.resolution,
      });
      queryClient.invalidateQueries({ queryKey: duplicateReviewKeys.all });
    },
    onError: (error) => {
      logger.error('[useResolveDuplicateReview] Failed', { error });
    },
  });
}
