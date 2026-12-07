/**
 * Face index API hooks — `/entities/platform/tenants/{tenantId}/face-indexes`.
 *
 * Addressed by TARGET tenant, not the caller's: a platform administrator manages every
 * tenant's biometric partitioning without joining each tenant. The routes live under the
 * entities root (API Gateway mounts each service at `/{root}/{proxy+}`), but gate on the
 * platform capability `platform.faces:*` — the carve-out keys on the capability, so a
 * tenant `*:*` is refused regardless of path.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import type {
  CreateFaceIndexInput,
  FaceIndex,
  FaceIndexErasure,
  FaceIndexList,
  UpdateFaceIndexInput,
} from '../types';

const basePath = (tenantId: string) =>
  `entities/platform/tenants/${encodeURIComponent(tenantId)}/face-indexes`;

export const faceIndexKeys = {
  all: ['platform', 'face-indexes'] as const,
  list: (tenantId: string) => ['platform', 'face-indexes', tenantId] as const,
  erasure: (tenantId: string, slug: string) =>
    ['platform', 'face-indexes', tenantId, slug, 'erasure'] as const,
};

/** Every index a tenant has, default first. Works when enrollment is off. */
export function useFaceIndexes(tenantId: string | null | undefined) {
  const id = tenantId ?? '';
  return useQuery<FaceIndexList>({
    queryKey: faceIndexKeys.list(id),
    enabled: id !== '',
    queryFn: async () => {
      const response = await api.get<ApiResponse<FaceIndexList>>(basePath(id));
      return response.data;
    },
  });
}

export function useCreateFaceIndex(tenantId: string) {
  const queryClient = useQueryClient();
  return useMutation<FaceIndex, Error, CreateFaceIndexInput>({
    mutationFn: async (input) => {
      const response = await api.post<ApiResponse<FaceIndex>>(basePath(tenantId), input);
      return response.data;
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: faceIndexKeys.list(tenantId) });
    },
  });
}

export function useUpdateFaceIndex(tenantId: string) {
  const queryClient = useQueryClient();
  return useMutation<FaceIndex, Error, { indexSlug: string; input: UpdateFaceIndexInput }>({
    mutationFn: async ({ indexSlug, input }) => {
      const response = await api.patch<ApiResponse<FaceIndex>>(
        `${basePath(tenantId)}/${encodeURIComponent(indexSlug)}`,
        input
      );
      return response.data;
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: faceIndexKeys.list(tenantId) });
    },
  });
}

/**
 * Request erasure. The API marks the row `erasing`, clears its routes and publishes the
 * job; the erasure worker — the only principal with DeleteCollection — does the rest.
 * Idempotent: a repeat returns the job as it stands.
 */
export function useRequestFaceIndexErasure(tenantId: string) {
  const queryClient = useQueryClient();
  return useMutation<FaceIndexErasure, Error, { indexSlug: string }>({
    mutationFn: async ({ indexSlug }) => {
      const response = await api.post<ApiResponse<FaceIndexErasure>>(
        `${basePath(tenantId)}/${encodeURIComponent(indexSlug)}/erasure`
      );
      return response.data;
    },
    onSuccess: (_data, { indexSlug }) => {
      void queryClient.invalidateQueries({ queryKey: faceIndexKeys.list(tenantId) });
      void queryClient.invalidateQueries({ queryKey: faceIndexKeys.erasure(tenantId, indexSlug) });
    },
  });
}

const faceIndexErasureStatuses = new Set([
  'requested',
  'running',
  'completed',
  'failed',
  'cancelled',
]);

function validateFaceIndexErasure(erasure: unknown): FaceIndexErasure {
  const status =
    typeof erasure === 'object' && erasure !== null && 'status' in erasure
      ? erasure.status
      : undefined;
  if (typeof status !== 'string' || !faceIndexErasureStatuses.has(status)) {
    throw new Error('Face index erasure returned an unsupported status');
  }
  return erasure as FaceIndexErasure;
}

export function getFaceIndexErasurePollingInterval(
  status: FaceIndexErasure['status'] | undefined,
  hasError: boolean
): number | false {
  if (hasError) return false;
  return status === 'requested' || status === 'running' ? 5000 : false;
}

/**
 * Poll an erasure job. 404 until requested; polls only while explicitly active.
 * The registry row is deleted LAST by the worker, so the slug keeps resolving until
 * the job is provably done.
 */
export function useFaceIndexErasure(tenantId: string, indexSlug: string | null) {
  const queryClient = useQueryClient();
  return useQuery<FaceIndexErasure>({
    queryKey: faceIndexKeys.erasure(tenantId, indexSlug ?? ''),
    enabled: !!indexSlug,
    queryFn: async () => {
      const response = await api.get<ApiResponse<FaceIndexErasure>>(
        `${basePath(tenantId)}/${encodeURIComponent(indexSlug ?? '')}/erasure`
      );
      const erasure = validateFaceIndexErasure(response.data);
      if (erasure.status === 'completed') {
        void queryClient.invalidateQueries({ queryKey: faceIndexKeys.list(tenantId) });
      }
      return erasure;
    },
    refetchInterval: (query) =>
      getFaceIndexErasurePollingInterval(query.state.data?.status, !!query.state.error),
    retry: false,
  });
}
