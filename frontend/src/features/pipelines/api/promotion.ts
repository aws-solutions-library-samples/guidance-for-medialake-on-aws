/**
 * Promotion API Hooks ("Promote With Confidence")
 *
 * - usePipelineAliases: environment truth (env → alias → served version + gap)
 * - usePromotionPreview: the SERVER-COMPOSED promotion diff — one
 *   response with guard, definition diff, override deltas, blast radius. The
 *   client renders it; it never assembles the diff itself.
 * - usePromoteAlias: the guarded alias-move operation. Enforcement
 *   (authorize('promote') + promotionSource guard) lives on the server
 *   operation; this hook just calls it and refreshes environment truth.
 */

import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { pipelineKeys } from './index';
import type { PipelineAliasesResponse, PromotionPreview, PromotionGuard } from '../types';

// Environment truth — aliases with served version + "N behind" gap

export function usePipelineAliases(pipelineId: string | undefined) {
  return useQuery({
    queryKey: pipelineKeys.custom(pipelineId ?? '', 'aliases'),
    queryFn: async () => {
      const response = await api.get<ApiResponse<PipelineAliasesResponse>>(
        `pipelines/${pipelineId}/aliases`
      );
      return response.data;
    },
    enabled: !!pipelineId,
    staleTime: 15 * 1000,
  });
}

// Server-composed promotion preview

export function usePromotionPreview(
  pipelineId: string | undefined,
  targetEnvironment: string | undefined,
  candidateVersion?: number,
  options?: { enabled?: boolean }
) {
  return useQuery({
    queryKey: pipelineKeys.custom(
      pipelineId ?? '',
      'promotion-preview',
      targetEnvironment ?? '',
      String(candidateVersion ?? 'latest')
    ),
    queryFn: async () => {
      const params = candidateVersion ? `?candidateVersion=${candidateVersion}` : '';
      const response = await api.get<ApiResponse<PromotionPreview>>(
        `pipelines/${pipelineId}/environments/${targetEnvironment}/promotion-preview${params}`
      );
      return response.data;
    },
    enabled: !!pipelineId && !!targetEnvironment && (options?.enabled ?? true),
  });
}

// The guarded promote operation — alias move

export interface PromoteAliasInput {
  pipelineId: string;
  alias: string;
  version: number;
  environment?: string;
}

export interface PromoteAliasResult {
  pipelineId: string;
  alias: string;
  version: number;
  environment: string | null;
  previousVersion: number | null;
  guard: PromotionGuard | null;
}

export function usePromoteAlias() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ pipelineId, alias, version, environment }: PromoteAliasInput) => {
      const response = await api.put<ApiResponse<PromoteAliasResult>>(
        `pipelines/${pipelineId}/aliases/${alias}`,
        { version, ...(environment ? { environment } : {}) }
      );
      return response.data;
    },
    onSuccess: (_data, { pipelineId }) => {
      // Live refresh on promotion: environment chips on every
      // surface re-read the truth.
      queryClient.invalidateQueries({ queryKey: pipelineKeys.custom(pipelineId, 'aliases') });
      queryClient.invalidateQueries({ queryKey: pipelineKeys.detail(pipelineId) });
      queryClient.invalidateQueries({ queryKey: pipelineKeys.lists() });
    },
  });
}
