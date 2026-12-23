/**
 * Query Hooks
 *
 * TanStack Query hooks for fetching asset data from the real backend API.
 */

import { useQuery, UseQueryOptions } from '@tanstack/react-query';
import { assetDetailKeys } from './keys';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import {
  transformApiAsset,
  type BackendAssetResponse,
} from '@/features/assets/utils/transformAsset';
import type { Asset } from '../types';

/**
 * Fetch asset by ID from the backend API
 */
export async function fetchAsset(id: string): Promise<Asset> {
  // `externalLocations` adds the Original (where a copied file lives in its source
  // system) to the component's locations. Only this page asks for it: it is a record,
  // shown beside the locations, and is never read for bytes.
  const response = await api.get<ApiResponse<BackendAssetResponse>>(`assets/${id}`, {
    searchParams: { include: 'externalLocations' },
  });
  return transformApiAsset(response.data);
}

/**
 * Hook to fetch a single asset by ID
 *
 * @param id - Asset ID
 * @param options - Additional query options
 * @returns Query result with asset data
 */
export function useAsset(
  id: string,
  options?: Omit<UseQueryOptions<Asset, Error>, 'queryKey' | 'queryFn'>
) {
  return useQuery({
    queryKey: assetDetailKeys.detail(id),
    queryFn: () => fetchAsset(id),
    staleTime: 5 * 60 * 1000, // 5 minutes
    gcTime: 10 * 60 * 1000, // 10 minutes (formerly cacheTime)
    enabled: !!id,
    // Nothing pushes representation changes to this page (a pipeline can remove one),
    // so opening the page rereads the asset even inside the stale window.
    refetchOnMount: 'always',
    ...options,
  });
}

/**
 * Prefetch asset data for faster navigation
 * Call this when hovering over asset cards
 *
 * @param queryClient - TanStack Query client
 * @param id - Asset ID to prefetch
 */
export function prefetchAsset(
  queryClient: ReturnType<typeof import('@tanstack/react-query').useQueryClient>,
  id: string
) {
  queryClient.prefetchQuery({
    queryKey: assetDetailKeys.detail(id),
    queryFn: () => fetchAsset(id),
    staleTime: 5 * 60 * 1000,
  });
}
