/**
 * AI Model Provider CRUD Hooks
 */

import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type InfiniteData,
} from '@tanstack/react-query';
import { api, createResourceHooks, type ApiListResponse, type ApiResponse } from '@/shared/api';
import type {
  Provider,
  ProviderModel,
  ProviderModelFacets,
  ProviderModelFilters,
  CreateProviderInput,
  UpdateProviderInput,
  ProviderFilters,
  TestModelInput,
  TestModelResult,
  HuggingFaceSettingsView,
  HuggingFaceSettingsPatch,
} from '../types';
import { providerKeys, providerModelKeys } from './modelKeys';

const hooks = createResourceHooks<
  Provider,
  CreateProviderInput,
  UpdateProviderInput,
  ProviderFilters
>({
  name: 'AiModelProvider',
  basePath: 'models/providers',
  keys: providerKeys,
  keyField: 'providerId',
  staleTime: 60 * 1000,
});

export const useProviders = hooks.useList;
export const useProvider = hooks.useDetail;
export const useCreateProvider = hooks.useCreate;
export const useUpdateProvider = hooks.useUpdate;
export const useDeleteProvider = hooks.useDelete;

/**
 * List the raw, synced models for a single provider (read-only). Backed by
 * `GET /models/providers/{providerId}/models`, which returns a standard
 * paginated list envelope.
 */
export function useProviderModels(providerId: string | undefined) {
  return useQuery({
    queryKey: providerKeys.custom('models', providerId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiListResponse<ProviderModel>>(
        `models/providers/${providerId}/models`
      );
      return response.data.items;
    },
    enabled: !!providerId,
    staleTime: 60 * 1000,
  });
}

/**
 * Map a frontend filter field to its API query parameter.
 *
 * The API contract is snake_case; frontend types are camelCase (enforced by
 * `types.test.ts`), so the translation lives here rather than leaking wire
 * naming into the feature's types.
 */
const PROVIDER_MODEL_PARAM_NAMES: Record<keyof ProviderModelFilters, string> = {
  q: 'q',
  providerId: 'provider_id',
  modelProvider: 'model_provider',
  status: 'status',
  inputModality: 'input_modality',
  outputModality: 'output_modality',
  capability: 'capability',
  streaming: 'streaming',
  access: 'access',
  sortBy: 'sort_by',
  sortOrder: 'sort_order',
};

/** Serialise catalog filters into the wire query string (skips empties). */
function providerModelParams(
  filters: ProviderModelFilters,
  pageSize: number,
  cursor?: string
): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value === undefined || value === null || value === '') continue;
    const name = PROVIDER_MODEL_PARAM_NAMES[key as keyof ProviderModelFilters] ?? key;
    params.set(name, String(value));
  }
  params.set('pageSize', String(pageSize));
  if (cursor) params.set('cursor', cursor);
  return params.toString();
}

/**
 * The provider values present in the catalog, for the filter dropdowns
 * (`GET /models/provider-models/facets`).
 *
 * Fetched rather than derived from the loaded rows: the grid holds only the
 * pages scrolled so far, so deriving would silently offer a partial list.
 * Scoped to one inference provider on the provider-detail screen.
 */
export function useProviderModelFacets(providerId?: string) {
  return useQuery<ProviderModelFacets>({
    queryKey: [...providerModelKeys.all, 'facets', providerId ?? 'all'],
    queryFn: async () => {
      const qs = providerId ? `?provider_id=${encodeURIComponent(providerId)}` : '';
      const response = await api.get<ApiResponse<ProviderModelFacets>>(
        `models/provider-models/facets${qs}`
      );
      return response.data;
    },
    staleTime: 5 * 60 * 1000,
  });
}

/**
 * Infinite (cursor-paginated) provider-model catalog query.
 *
 * Global by default (`GET /models/provider-models` — the Models tab); pass
 * `providerId` to scope it to one provider (`GET /models/providers/{id}/models`
 * — the provider detail screen). Search, filters, and inline sort are all
 * server-side (`q`, facet params, `sort_by`/`sort_order`).
 */
export function useProviderModelsInfinite(
  filters: ProviderModelFilters,
  options?: { providerId?: string; pageSize?: number; enabled?: boolean }
) {
  const pageSize = options?.pageSize ?? 25;
  const providerId = options?.providerId;
  const basePath = providerId ? `models/providers/${providerId}/models` : 'models/provider-models';

  return useInfiniteQuery<
    ApiListResponse<ProviderModel>,
    Error,
    InfiniteData<ApiListResponse<ProviderModel>>,
    readonly unknown[],
    string | undefined
  >({
    queryKey: [...providerModelKeys.list(filters), providerId ?? 'all', pageSize, 'infinite'],
    queryFn: async ({ pageParam }) => {
      const qs = providerModelParams(filters, pageSize, pageParam);
      return api.get<ApiListResponse<ProviderModel>>(`${basePath}?${qs}`);
    },
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage) =>
      lastPage.data.pagination.hasMore
        ? (lastPage.data.pagination.nextCursor ?? undefined)
        : undefined,
    staleTime: 60 * 1000,
    enabled: options?.enabled ?? true,
  });
}

/**
 * One-shot model validation (`POST /models/test`) — direct provider
 * invocation with a structured pass/fail verdict. Provider failures come back
 * HTTP 200 with `ok: false` + a hint, so the dialog renders them rather than
 * throwing.
 */
export function useTestModel() {
  return useMutation<TestModelResult, Error, TestModelInput>({
    mutationFn: async (input) => {
      const response = await api.post<ApiResponse<TestModelResult>>('models/test', input);
      return response.data;
    },
  });
}

/** `POST /providers/{id}/sync` acceptance payload. */
export interface SyncProviderResult {
  providerId: string;
  status: string;
  message: string;
}

/** How long a manual sync typically needs before its writes are readable. */
const SYNC_SETTLE_MS = 30_000;

/**
 * Trigger a manual catalog sync (`POST /models/providers/{id}/sync`).
 *
 * The sync runs asynchronously in the catalog-sync worker (202), so results
 * are not readable on response. On success this schedules an invalidation of
 * the provider + catalog queries after the sync has typically settled, so
 * `lastSyncedAt`, `modelCount`, and the model grid refresh without a manual
 * reload.
 */
export function useSyncProvider() {
  const queryClient = useQueryClient();
  return useMutation<SyncProviderResult, Error, string>({
    mutationFn: async (providerId) => {
      const response = await api.post<ApiResponse<SyncProviderResult>>(
        `models/providers/${providerId}/sync`,
        {}
      );
      return response.data;
    },
    onSuccess: () => {
      // Deliberately NOT cleaned up on unmount: the invalidation should land
      // even if the user navigates away, so the next visit shows fresh data.
      setTimeout(() => {
        void queryClient.invalidateQueries({ queryKey: providerKeys.all });
        void queryClient.invalidateQueries({ queryKey: providerModelKeys.all });
      }, SYNC_SETTLE_MS);
    },
  });
}

/**
 * What the Hugging Face provider card shows: billing in effect, each downstream with its
 * data posture and acceptance, the recommendation, and the reviewed models
 * (`GET /models/providers/{providerId}/huggingface`). Never contains the token.
 */
export function useHuggingFaceSettings(providerId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: providerKeys.custom('huggingface', providerId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<HuggingFaceSettingsView>>(
        `models/providers/${providerId}/huggingface`
      );
      return response.data;
    },
    enabled: Boolean(providerId) && enabled,
    staleTime: 30 * 1000,
  });
}

/**
 * Patch the Hugging Face settings through the provider update. The server re-checks the
 * token when billing changes and refuses a downstream whose posture is not accepted.
 */
export function useUpdateHuggingFaceSettings(providerId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (patch: HuggingFaceSettingsPatch) =>
      api.patch<ApiResponse<Provider>>(`models/providers/${providerId}`, {
        config: { huggingface: patch },
      }),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: providerKeys.custom('huggingface', providerId) }),
        queryClient.invalidateQueries({ queryKey: providerKeys.detail(providerId) }),
        queryClient.invalidateQueries({ queryKey: providerKeys.custom('models', providerId) }),
        queryClient.invalidateQueries({ queryKey: providerModelKeys.all }),
      ]);
    },
  });
}
