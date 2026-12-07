/**
 * Search Indexes API Hooks
 *
 * React Query hooks for search index CRUD operations and custom actions.
 * Uses the unified API client and resource hooks factory.
 */

import { useQuery } from '@tanstack/react-query';
import {
  createResourceHooks,
  createQueryKeys,
  createFlexibleActionMutation,
  api,
  type ApiResponse,
} from '@/shared/api';
import type {
  SearchIndex,
  CreateSearchIndexInput,
  UpdateSearchIndexInput,
  SearchIndexFilters,
  VectorIndex,
  VectorIndexFilters,
} from '../types';

// Query Keys

export const searchIndexKeys = createQueryKeys<SearchIndexFilters>('search-indexes');

// Resource Hooks

const searchIndexHooks = createResourceHooks<
  SearchIndex,
  CreateSearchIndexInput,
  UpdateSearchIndexInput,
  SearchIndexFilters
>({
  name: 'SearchIndex',
  basePath: 'indexes/search-indexes',
  keys: searchIndexKeys,
  keyField: 'indexId',
});

// CRUD Hooks

export const useSearchIndexes = searchIndexHooks.useList;
export const useSearchIndex = searchIndexHooks.useDetail;
export const useCreateSearchIndex = searchIndexHooks.useCreate;
export const useUpdateSearchIndex = searchIndexHooks.useUpdate;
export const useDeleteSearchIndex = searchIndexHooks.useDelete;

// Custom Action Mutations

/**
 * Activate a deactivated search index.
 */
export const useActivateSearchIndex = createFlexibleActionMutation<SearchIndex, { id: string }>({
  name: 'ActivateSearchIndex',
  basePath: 'indexes/search-indexes/{id}',
  action: 'activate',
  transformResponse: (response) => (response as ApiResponse<SearchIndex>).data,
  invalidateKeys: (_queryClient, { id }) => [
    [...searchIndexKeys.detail(id)],
    [...searchIndexKeys.lists()],
  ],
});

/**
 * Deactivate an active search index.
 */
export const useDeactivateSearchIndex = createFlexibleActionMutation<SearchIndex, { id: string }>({
  name: 'DeactivateSearchIndex',
  basePath: 'indexes/search-indexes/{id}',
  action: 'deactivate',
  transformResponse: (response) => (response as ApiResponse<SearchIndex>).data,
  invalidateKeys: (_queryClient, { id }) => [
    [...searchIndexKeys.detail(id)],
    [...searchIndexKeys.lists()],
  ],
});

// Vector Index Registry (read-only)

export const vectorIndexKeys = createQueryKeys<VectorIndexFilters>('vector-indexes');

/**
 * List the vector index registry.
 *
 * A plain `useQuery` over the shared `api` client rather than
 * `createResourceHooks`, and the reason is a type that would otherwise have to
 * lie: the factory constrains its entity to `BaseEntity`, which requires
 * `tenantId`, and a vector index HAS no tenant. `VectorIndex` (the domain record)
 * carries no tenant field at all — these are platform-level spaces provisioned
 * per deployment, not per tenant — so satisfying the constraint would mean adding
 * a `tenantId` the API does not return. That is exactly the kind of declared-but-
 * absent field that made the search-index type claim `storageBackend` and
 * `isSystem` while the list endpoint withheld both.
 *
 * READ-ONLY, so there is no create/update/delete counterpart. Every record is
 * `provisioningMode: 'system'` and a vector index's identity IS its geometry plus
 * its (modality, representation, granularity) triple — which is why a query
 * vector from one must never be matched against another. Changing any of it means
 * re-embedding the corpus; the sanctioned path is minting a revision and
 * repointing the route, which is a deployment rather than a form.
 *
 * `staleTime` is generous because the registry only changes on deploy.
 */
export function useVectorIndexes() {
  return useQuery({
    queryKey: [...vectorIndexKeys.lists()],
    queryFn: async () => {
      const response =
        await api.get<ApiResponse<{ items: VectorIndex[] }>>('indexes/vector-indexes');
      return response.data;
    },
    staleTime: 5 * 60 * 1000,
  });
}
