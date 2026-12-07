/**
 * Search Profile API hooks.
 *
 * Administration lives in the CONFIG service (`config/settings/search/...`)
 * because config owns tenant settings. Search only READS profiles, from a local
 * projection fed by config's events — so publishing here is what makes a profile
 * visible to search, not a direct write to the search service.
 */

import {
  createFlexibleActionMutation,
  createQueryKeys,
  createResourceHooks,
  type ApiResponse,
} from '@/shared/api';
import { api } from '@/shared/api';
import { useQuery } from '@tanstack/react-query';

import type {
  CreateSearchProfileInput,
  BindableFieldCatalog,
  ProfileDependencies,
  ProfileValidation,
  SearchProfile,
  SearchProfileFilters,
  UpdateSearchProfileInput,
} from '../types';

const BASE_PATH = 'config/settings/search/profiles';

export const searchProfileKeys = createQueryKeys<SearchProfileFilters>('search-profiles');

const hooks = createResourceHooks<
  SearchProfile,
  CreateSearchProfileInput,
  UpdateSearchProfileInput,
  SearchProfileFilters
>({
  name: 'SearchProfile',
  basePath: BASE_PATH,
  keys: searchProfileKeys,
  keyField: 'profileId',
  // A profile edit returns it to `draft` and bumps its revision, so the whole
  // record changes shape server-side; PUT (not PATCH) matches the backend route.
  updateMethod: 'put',
});

export const useSearchProfiles = hooks.useList;
export const useSearchProfile = hooks.useDetail;
export const useCreateSearchProfile = hooks.useCreate;
export const useUpdateSearchProfile = hooks.useUpdate;
export const useDeleteSearchProfile = hooks.useDelete;

/**
 * Dry-run the publish gate — the admin's answer to "what will break?".
 *
 * Read-only despite being a POST: it reports which bindings would be unavailable
 * so a coverage gap is visible BEFORE it becomes an empty facet.
 */
export const useValidateSearchProfile = createFlexibleActionMutation<
  ProfileValidation,
  { id: string }
>({
  name: 'ValidateSearchProfile',
  basePath: `${BASE_PATH}/{id}`,
  action: 'validate',
  method: 'POST',
  // The mutation receives the full { data, meta } envelope, not the payload.
  transformResponse: (response) => (response as ApiResponse<ProfileValidation>).data,
});

/**
 * Publish at whatever status the profile's real coverage supports.
 *
 * May legitimately return `published_degraded` or `blocked` — the caller must
 * surface which, rather than assuming success.
 */
export const usePublishSearchProfile = createFlexibleActionMutation<SearchProfile, { id: string }>({
  name: 'PublishSearchProfile',
  basePath: `${BASE_PATH}/{id}`,
  action: 'publish',
  method: 'POST',
  transformResponse: (response) => (response as ApiResponse<SearchProfile>).data,
  invalidateKeys: () => [[...searchProfileKeys.lists()]],
});

export const useArchiveSearchProfile = createFlexibleActionMutation<SearchProfile, { id: string }>({
  name: 'ArchiveSearchProfile',
  basePath: `${BASE_PATH}/{id}`,
  action: 'archive',
  method: 'POST',
  transformResponse: (response) => (response as ApiResponse<SearchProfile>).data,
  invalidateKeys: () => [[...searchProfileKeys.lists()]],
});

/** Per-field coverage: which bindings resolve, and to which physical field. */
export function useProfileDependencies(profileId: string | undefined) {
  return useQuery({
    queryKey: [...searchProfileKeys.detail(profileId ?? ''), 'dependencies'],
    queryFn: async () => {
      const response = await api.get<ApiResponse<ProfileDependencies>>(
        `${BASE_PATH}/${profileId}/dependencies`
      );
      return response.data;
    },
    enabled: Boolean(profileId),
  });
}

/**
 * The catalog of fields an author may bind, from the activated projection.
 *
 * Distinct from `useProfileDependencies`: that reports how one profile's existing
 * fields resolve, so it cannot supply options for a field the profile has not
 * bound yet — including every field on a brand-new profile.
 */
export function useBindableFields() {
  return useQuery({
    queryKey: ['search-profiles', 'bindable-fields'],
    queryFn: async () => {
      const response = await api.get<ApiResponse<BindableFieldCatalog>>(
        'config/settings/search/fields'
      );
      return response.data;
    },
    // The projection changes only when Index Management activates a revision.
    staleTime: 5 * 60 * 1000,
  });
}

/**
 * A vector index as the Semantic channels picker sees it — what a channel is built from,
 * served by Config (`search:read`) rather than the platform-plane Indexes API, which a
 * tenant admin cannot read.
 */
export interface AuthoringVectorIndex {
  slug: string;
  name: string;
  description?: string | null;
  modality: string;
  representation: string;
  granularity?: string | null;
  embeddingSpace?: string | null;
  expectedModels?: { modelId?: string; modelVersion?: string; providerId?: string }[];
  geometry: { dimension: number };
  status: string;
}

/** The tenant's active vector indexes, for the Semantic channels picker. */
export function useAuthoringVectorIndexes() {
  return useQuery({
    queryKey: ['search-profiles', 'vector-indexes'],
    queryFn: async () => {
      const response = await api.get<ApiResponse<{ items: AuthoringVectorIndex[] }>>(
        'config/settings/search/vector-indexes'
      );
      return response.data;
    },
    staleTime: 5 * 60 * 1000,
  });
}

/** The tenant default — the profile a caller resolves to with no explicit choice. */
export function useDefaultProfile() {
  return useQuery({
    queryKey: ['search-profiles', 'default'],
    queryFn: async () => {
      const response = await api.get<ApiResponse<{ profileId: string | null }>>(
        'config/settings/search/default-profile'
      );
      return response.data;
    },
  });
}

export const useSetDefaultProfile = createFlexibleActionMutation<
  { profileId: string },
  { profileId: string }
>({
  name: 'SetDefaultSearchProfile',
  basePath: 'config/settings/search/default-profile',
  method: 'PUT',
  transformRequest: ({ profileId }) => ({ profileId }),
  transformResponse: (response) => (response as ApiResponse<{ profileId: string }>).data,
  invalidateKeys: () => [[...searchProfileKeys.lists()], ['search-profiles', 'default']],
});
