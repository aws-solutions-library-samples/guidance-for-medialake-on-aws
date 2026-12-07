/**
 * Model Policy hooks.
 *
 * The tenant model policy is a singleton (`backend/src/models/api/routes/*-policy.ts`):
 * there is at most one, keyed only by tenant. That shapes both hooks here.
 *
 * - `useModelPolicy` reads via `GET /models/policies` (the list route) rather than
 *   `GET /models/policies/{id}`. The detail route answers 404 when no policy has
 *   been configured yet, which the shared client surfaces as an error — but "not
 *   configured" is the normal starting state for every tenant, not a failure. The
 *   list route returns `[]` for that case, so absence becomes a `null` value the
 *   editor can render a form for.
 *
 * - `useSaveModelPolicy` picks `POST` (create, 201) or `PATCH` (update) from
 *   whether a policy currently exists. The backend refuses `POST` on an existing
 *   policy with 409 and `PATCH` on a missing one with 404, so the caller would
 *   otherwise have to know which verb applies; the hook owns that decision.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, type ApiListResponse, type ApiResponse } from '@/shared/api';
import type { ModelPolicy, UpdatePolicyInput } from '../types';
import { policyKeys } from './modelKeys';

/** Query key for the singleton. A stable custom key, since there is no id to detail() on. */
const POLICY_KEY = policyKeys.custom('current');

/** The path segment the PATCH route expects. Ignored server-side (singleton). */
const SINGLETON_PATH_ID = 'current';

/** The tenant's policy, or `null` when none has been configured yet. */
export function useModelPolicy() {
  return useQuery<ModelPolicy | null>({
    queryKey: POLICY_KEY,
    queryFn: async () => {
      const response = await api.get<ApiListResponse<ModelPolicy>>('models/policies');
      return response.data.items[0] ?? null;
    },
    staleTime: 30 * 1000,
  });
}

export interface SaveModelPolicyArgs {
  input: UpdatePolicyInput;
  /** Whether a policy already exists — selects create vs update. */
  exists: boolean;
}

/** Create or replace the tenant's policy; refreshes the cached singleton on success. */
export function useSaveModelPolicy() {
  const queryClient = useQueryClient();
  return useMutation<ModelPolicy, Error, SaveModelPolicyArgs>({
    mutationFn: async ({ input, exists }) => {
      const response = exists
        ? await api.patch<ApiResponse<ModelPolicy>>(`models/policies/${SINGLETON_PATH_ID}`, input)
        : await api.post<ApiResponse<ModelPolicy>>('models/policies', input);
      return response.data;
    },
    onSuccess: (policy) => {
      queryClient.setQueryData(POLICY_KEY, policy);
      void queryClient.invalidateQueries({ queryKey: policyKeys.all });
    },
  });
}
