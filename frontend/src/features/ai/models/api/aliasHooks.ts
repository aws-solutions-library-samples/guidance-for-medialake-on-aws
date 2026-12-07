/**
 * Model Alias hooks.
 *
 * CRUD over the unified `/v1/models/aliases` resource (one route = passthrough,
 * many prioritized routes = rule-based routing), plus `useSelectable` for the
 * capability-filtered union of aliases + onboarded provider models that powers
 * the route-target picker.
 */

import { useQuery } from '@tanstack/react-query';
import { api, createResourceHooks } from '@/shared/api';
import type {
  Alias,
  CreateAliasInput,
  UpdateAliasInput,
  AliasFilters,
  SelectableItem,
  Capability,
} from '../types';
import { aliasKeys } from './modelKeys';

const hooks = createResourceHooks<Alias, CreateAliasInput, UpdateAliasInput, AliasFilters>({
  name: 'ModelAlias',
  basePath: 'models/aliases',
  keys: aliasKeys,
  keyField: 'aliasId',
  staleTime: 30 * 1000,
});

export const useAliases = hooks.useList;
export const useAlias = hooks.useDetail;
export const useCreateAlias = hooks.useCreate;
export const useUpdateAlias = hooks.useUpdate;
export const useDeleteAlias = hooks.useDelete;

interface SelectableResponse {
  data: { items: SelectableItem[] };
}

/**
 * Fetch the capability-filtered union of aliases + onboarded provider models.
 * Used by the route-target picker (and any model selector).
 */
export function useSelectable(capability?: Capability, options?: { enabled?: boolean }) {
  return useQuery<SelectableItem[]>({
    queryKey: aliasKeys.custom('selectable', capability ?? 'all'),
    queryFn: async () => {
      const qs = capability ? `?capability=${encodeURIComponent(capability)}` : '';
      const response = await api.get<SelectableResponse>(`models/selectable${qs}`);
      return response.data.items;
    },
    staleTime: 60 * 1000,
    enabled: options?.enabled ?? true,
  });
}
