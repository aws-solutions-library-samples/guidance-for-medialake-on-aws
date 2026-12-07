/**
 * Pipeline Versions API Hook
 *
 * Wraps `GET /pipelines/{id}/versions` — the backend's version snapshots
 * (one per deploy, keyed `PIPELINE#{id}#VERSION#{n}`). The canvas version-
 * history modal renders these so previous versions are visible; without this
 * hook the modal only knew the client store's single in-memory version.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { pipelineKeys } from './index';

/** One version snapshot as returned by the versions list endpoint. */
export interface PipelineVersionSummary {
  version: number;
  createdAt: string | null;
  pipelineId: string;
}

export interface PipelineVersionsResponse {
  versions: PipelineVersionSummary[];
  nextCursor: string | null;
  pipelineId: string;
  currentVersion: number;
}

/**
 * List a pipeline's persisted version snapshots (newest-first is applied by the
 * consumer). Disabled for a new/unsaved pipeline (no id yet).
 */
export function usePipelineVersions(pipelineId: string | undefined) {
  return useQuery({
    queryKey: pipelineKeys.custom(pipelineId ?? '', 'versions'),
    queryFn: async () => {
      const response = await api.get<ApiResponse<PipelineVersionsResponse>>(
        `pipelines/${pipelineId}/versions`
      );
      return response.data;
    },
    enabled: !!pipelineId,
    staleTime: 15 * 1000,
  });
}

export interface RestoreVersionResult {
  pipelineId: string;
  newVersion: number;
  rolledBackTo: number;
}

/**
 * Restore an earlier version: `POST /pipelines/{id}/rollback` writes that version's
 * configuration back to the pipeline as a new version (the history keeps every one).
 * The pipeline record and its version list are refetched afterwards.
 */
export function useRestorePipelineVersion(pipelineId: string | undefined) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (targetVersion: number) => {
      const response = await api.post<ApiResponse<RestoreVersionResult>>(
        `pipelines/${pipelineId}/rollback`,
        { targetVersion }
      );
      return response.data;
    },
    onSuccess: () =>
      Promise.all([
        queryClient.invalidateQueries({
          queryKey: pipelineKeys.custom(pipelineId ?? '', 'versions'),
        }),
        queryClient.invalidateQueries({ queryKey: pipelineKeys.detail(pipelineId ?? '') }),
      ]),
  });
}
