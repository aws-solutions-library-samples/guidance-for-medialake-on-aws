/**
 * Search provider API hooks.
 *
 * Providers live in the SEARCH service (`search/providers`), not Config: the
 * knowledge base is Search's own runtime resource, and the query path reads it
 * from Search's own table. Every mutation is ACCEPTED (202) — the row's `status`
 * is the progress indicator, so the list refetches on an interval while any
 * provider is provisioning, syncing or deleting.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api, type ApiResponse } from '@/shared/api';

import type {
  CreateSearchProviderInput,
  SearchProvider,
  SearchProviderListSummary,
} from '../types';

const BASE_PATH = 'search/providers';

export const searchProviderKeys = {
  all: ['search-providers'] as const,
  list: () => [...searchProviderKeys.all, 'list'] as const,
  detail: (id: string) => [...searchProviderKeys.all, 'detail', id] as const,
};

/** The list envelope: items in `data`, availability riding in `meta.summary`. */
interface ListResponse {
  data: { items: SearchProvider[] };
  meta?: { summary?: SearchProviderListSummary };
}

export interface SearchProvidersResult {
  providers: SearchProvider[];
  availability: SearchProviderListSummary['availability'] | null;
  maxProvidersPerTenant: number;
}

const IN_FLIGHT: ReadonlySet<string> = new Set([
  'provisioning',
  'initial_sync',
  'syncing',
  'deleting',
]);

/** Poll while something is happening server-side; stop once every row is settled. */
export function providersInFlight(providers: SearchProvider[] | undefined): boolean {
  return (providers ?? []).some((p) => IN_FLIGHT.has(p.status));
}

export function useSearchProviders() {
  return useQuery({
    queryKey: searchProviderKeys.list(),
    queryFn: async (): Promise<SearchProvidersResult> => {
      const response = await api.get<ListResponse>(BASE_PATH);
      return {
        providers: response.data.items,
        availability: response.meta?.summary?.availability ?? null,
        maxProvidersPerTenant: response.meta?.summary?.limits.maxProvidersPerTenant ?? 1,
      };
    },
    // A knowledge base spends minutes in CREATING and a sync minutes to hours; polling
    // only while a row is in flight keeps the settled page free of traffic.
    refetchInterval: (query) => (providersInFlight(query.state.data?.providers) ? 10_000 : false),
  });
}

export function useSearchProvider(providerId: string | undefined) {
  return useQuery({
    queryKey: searchProviderKeys.detail(providerId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<SearchProvider>>(`${BASE_PATH}/${providerId}`);
      return response.data;
    },
    enabled: Boolean(providerId),
    refetchInterval: (query) =>
      query.state.data && IN_FLIGHT.has(query.state.data.status) ? 10_000 : false,
  });
}

export function useCreateSearchProvider() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: CreateSearchProviderInput) => {
      const response = await api.post<ApiResponse<SearchProvider>>(BASE_PATH, input);
      return response.data;
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: searchProviderKeys.all }),
  });
}

export function useDeleteSearchProvider() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (providerId: string) => {
      const response = await api.delete<ApiResponse<SearchProvider>>(`${BASE_PATH}/${providerId}`);
      return response.data;
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: searchProviderKeys.all }),
  });
}

export function useSyncSearchProvider() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (providerId: string) => {
      const response = await api.post<ApiResponse<SearchProvider>>(
        `${BASE_PATH}/${providerId}/sync`,
        {}
      );
      return response.data;
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: searchProviderKeys.all }),
  });
}
