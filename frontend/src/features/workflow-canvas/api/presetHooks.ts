/**
 * Node Presets React Query Hooks.
 *
 * Reads: per-node preset lists (with node-version applicability), the
 * cross-node "all my presets" library, and version history.
 * Writes: tenant create/update/delete, save-as-preset from an instance,
 * platform version publish, deprecate, and copy-to-tenant.
 *
 * @
 */

import type { InfiniteData } from '@tanstack/react-query';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, ApiError } from '@/shared/api';
import type { ApiResponse, ApiListResponse } from '@/shared/api';
import { createQueryKeys } from '@/shared/api';
import type {
  NodePreset,
  NodePresetVersion,
  PresetOrigin,
  PresetFacets,
  PresetFilters,
  PresetScope,
  CreatePresetInput,
  UpdatePresetInput,
  SaveAsPresetInput,
  PublishPresetVersionInput,
  CopyPresetInput,
} from './presetTypes';

const ONE_MINUTE = 60 * 1000;

/** Query key factory for node presets, per the shared createQueryKeys pattern. */
export const presetKeys = createQueryKeys<PresetFilters>('node-presets');

// Reads

function buildParams(filters?: PresetFilters): string {
  const params = new URLSearchParams();
  if (filters?.nodeVersion) params.set('nodeVersion', filters.nodeVersion);
  if (filters?.includeDeprecated) params.set('includeDeprecated', 'true');
  if (filters?.scope) params.set('scope', filters.scope);
  if (filters?.search) params.set('search', filters.search);
  // Comma-separated multi-value axes. An EMPTY array is deliberately omitted
  // rather than sent as `origin=`: the server reads a blank value as "no filter"
  // anyway, and sending it would put a meaningless param in every query key.
  if (filters?.origin?.length) params.set('origin', filters.origin.join(','));
  if (filters?.nodeId?.length) params.set('nodeId', filters.nodeId.join(','));
  if (filters?.tags?.length) params.set('tags', filters.tags.join(','));
  if (filters?.sortBy) params.set('sort_by', filters.sortBy);
  if (filters?.sortOrder) params.set('sort_order', filters.sortOrder);
  if (filters?.pageSize) params.set('pageSize', String(filters.pageSize));
  if (filters?.nextCursor) params.set('cursor', filters.nextCursor);
  return params.toString();
}

/**
 * Presets applicable to a node (the preset picker).
 *
 * When `nodeVersion` is provided the list is applicability-filtered by
 * range satisfaction and includes the synthesized read-only "Default".
 */
export function useNodePresets(nodeId: string, filters?: PresetFilters) {
  return useQuery({
    queryKey: presetKeys.custom('node', nodeId, JSON.stringify(filters ?? {})),
    queryFn: async () => {
      const qs = buildParams(filters);
      const url = qs ? `nodes/${nodeId}/presets?${qs}` : `nodes/${nodeId}/presets`;
      const response = await api.get<ApiListResponse<NodePreset>>(url);
      return response.data.items;
    },
    enabled: !!nodeId,
    staleTime: ONE_MINUTE,
  });
}

/**
 * Cross-node "all my presets" library — single-page variant.
 *
 * Prefer {@link usePresetLibraryInfinite} for the management grid; this remains
 * for callers that genuinely want one page (and for tests).
 */
export function usePresetLibrary(filters?: PresetFilters) {
  return useQuery({
    queryKey: filters ? presetKeys.list(filters) : presetKeys.lists(),
    queryFn: async () => {
      const qs = buildParams(filters);
      const url = qs ? `nodes/presets?${qs}` : 'nodes/presets';
      const response = await api.get<ApiListResponse<NodePreset>>(url);
      return response.data;
    },
    staleTime: ONE_MINUTE,
  });
}

/**
 * The library envelope plus the degraded-mode flag the DynamoDB fallback sets.
 *
 * Declared as a per-feature extension of `ApiListResponse` rather than by widening
 * the shared `ResponseMeta`, which is the convention the reviews listing already
 * established for a `meta.summary` payload: the summary's shape is per-endpoint, so
 * a shared `Record<string, unknown>` would type-check every misread of it.
 */
export type PresetLibraryEnvelope = ApiListResponse<NodePreset> & {
  meta?: { summary?: { degraded?: boolean; reason?: string } };
};

/**
 * True when ANY loaded page was served by the search-outage fallback.
 *
 * Any, not the latest: pages accumulate, so one degraded page means the list as a
 * whole is no longer fully sorted or searched, even if a later page succeeded.
 */
export function presetLibraryIsDegraded(
  data: InfiniteData<PresetLibraryEnvelope> | undefined
): boolean {
  return Boolean(data?.pages.some((page) => page.meta?.summary?.degraded));
}

/**
 * Cursor/infinite variant of the library, for the data-grid's server mode.
 *
 * Returns the FULL envelope per page (not `response.data`), because that is what
 * `useInfiniteListAdapter` flattens — it reads `page.data.items`. Returning the
 * unwrapped payload here would type-check against a plain `useInfiniteQuery` and
 * then hand the adapter pages with no `.data`, i.e. an always-empty grid.
 *
 * `nextCursor` is intentionally NOT part of `filters`: it is the page param and
 * lives in `pageParam`. Passing it in `filters` would put the cursor in the query
 * key and make every page its own query.
 */
export function usePresetLibraryInfinite(
  filters?: Omit<PresetFilters, 'nextCursor'>,
  options?: { pageSize?: number; enabled?: boolean }
) {
  const pageSize = options?.pageSize ?? 100;
  return useInfiniteQuery<
    PresetLibraryEnvelope,
    ApiError,
    InfiniteData<PresetLibraryEnvelope>,
    readonly unknown[],
    string | undefined
  >({
    queryKey: presetKeys.custom('library', JSON.stringify({ ...filters, pageSize })),
    queryFn: async ({ pageParam }) => {
      const qs = buildParams({ ...filters, pageSize, nextCursor: pageParam });
      return api.get<PresetLibraryEnvelope>(qs ? `nodes/presets?${qs}` : 'nodes/presets');
    },
    initialPageParam: undefined,
    getNextPageParam: (lastPage) => lastPage.data.pagination.nextCursor ?? undefined,
    staleTime: ONE_MINUTE,
    enabled: options?.enabled ?? true,
  });
}

/**
 * Distinct filter axes for the library's controls.
 *
 * Scoped exactly like the list it filters, so the offered values always match the
 * slice being shown. Never throws on a search outage — the server returns empty
 * axes instead, which the controls render as "no options yet".
 */
export function usePresetFacets(scope?: PresetScope) {
  return useQuery({
    queryKey: presetKeys.custom('facets', scope ?? 'mine'),
    queryFn: async () => {
      const qs = scope ? `?scope=${encodeURIComponent(scope)}` : '';
      const response = await api.get<ApiResponse<PresetFacets>>(`nodes/presets/facets${qs}`);
      return response.data;
    },
    // Longer than a list read: the value space of nodes/origins/tags changes far
    // less often than the presets themselves, and this feeds filter controls.
    staleTime: 5 * ONE_MINUTE,
  });
}

/** A single preset's current record.
 *
 * Retries transient failures but never a 404. `retry: false` used to cover both,
 * which meant one network blip made the provenance chip report a preset as gone —
 * the chip drives its "source no longer available" state off `isError`, so a
 * momentary failure was indistinguishable from a deletion. A 404 IS the answer and
 * must not be retried; anything else deserves a second attempt.
 *
 * Note a soft-deleted preset now resolves 200 with `deleted: true` rather than 404,
 * so "deleted" is data here, not an error.
 */
export function usePreset(nodeId: string, presetId: string | null | undefined) {
  return useQuery({
    queryKey: presetKeys.custom('detail', nodeId, presetId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<NodePreset>>(
        `nodes/${nodeId}/presets/${presetId}`
      );
      return response.data;
    },
    enabled: !!nodeId && !!presetId,
    staleTime: ONE_MINUTE,
    retry: (failureCount, error) => {
      if (error instanceof ApiError && (error.status === 404 || error.status === 403)) return false;
      return failureCount < 2;
    },
  });
}

/** Version history — system/platform presets only. */
export function usePresetVersions(nodeId: string, presetId: string | null | undefined) {
  return useQuery({
    queryKey: presetKeys.custom('versions', nodeId, presetId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiListResponse<NodePresetVersion>>(
        `nodes/${nodeId}/presets/${presetId}/versions`
      );
      return response.data.items;
    },
    enabled: !!nodeId && !!presetId,
    staleTime: ONE_MINUTE,
  });
}

// Mutations

function useInvalidatePresets() {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: presetKeys.all });
  };
}

/**
 * Resolve the node a mutation targets.
 *
 * Every write hook takes an OPTIONAL hook-level `nodeId` and also accepts one per
 * call. The per-call form is what the cross-node management grid needs: its rows
 * span node types, so a hook bound to a single node at mount cannot serve them —
 * which is why the page previously hand-rolled its own `useMutation` calls with
 * raw `api.*` and, in doing so, lost the hooks' cache invalidation and error
 * handling. Hook-level binding stays supported for the per-preset dialogs.
 */
function resolveNodeId(perCall: string | undefined, bound: string | undefined): string {
  const nodeId = perCall ?? bound;
  if (!nodeId) {
    // Thrown rather than silently building `nodes/undefined/presets/...`, which
    // the API answers with a confusing 404 for a preset that does exist.
    throw new Error('preset mutation requires a nodeId (per call or bound at the hook)');
  }
  return nodeId;
}

/** Create a preset (tenant, or platform for platform admins). */
export function useCreatePreset(nodeId?: string) {
  const invalidate = useInvalidatePresets();
  return useMutation({
    mutationFn: async (input: CreatePresetInput & { nodeId?: string }) => {
      const { nodeId: perCall, ...body } = input;
      const target = resolveNodeId(perCall, nodeId);
      const response = await api.post<ApiResponse<NodePreset>>(`nodes/${target}/presets`, body);
      return response.data;
    },
    onSuccess: invalidate,
  });
}

/** Save a configured node instance as a tenant preset. */
export function useSaveAsPreset(nodeId: string) {
  const invalidate = useInvalidatePresets();
  return useMutation({
    mutationFn: async (input: SaveAsPresetInput) => {
      const response = await api.post<ApiResponse<NodePreset>>(
        `nodes/${nodeId}/presets/from-instance`,
        input
      );
      return response.data;
    },
    onSuccess: invalidate,
  });
}

/** Update a preset (tenant mutable path — revision bump; 409 on conflict). */
export function useUpdatePreset(nodeId?: string) {
  const invalidate = useInvalidatePresets();
  return useMutation({
    mutationFn: async ({
      presetId,
      data,
      nodeId: perCall,
    }: {
      presetId: string;
      data: UpdatePresetInput;
      nodeId?: string;
    }) => {
      const target = resolveNodeId(perCall, nodeId);
      const response = await api.patch<ApiResponse<NodePreset>>(
        `nodes/${target}/presets/${presetId}`,
        data
      );
      return response.data;
    },
    onSuccess: invalidate,
  });
}

/** Delete a tenant preset (snapshot semantics: instances keep their config). */
export function useDeletePreset(nodeId?: string) {
  const invalidate = useInvalidatePresets();
  return useMutation({
    mutationFn: async (variables: string | { presetId: string; nodeId?: string }) => {
      const { presetId, nodeId: perCall } =
        typeof variables === 'string' ? { presetId: variables, nodeId: undefined } : variables;
      const target = resolveNodeId(perCall, nodeId);
      await api.delete(`nodes/${target}/presets/${presetId}`);
      return presetId;
    },
    onSuccess: invalidate,
  });
}

/** Restore a soft-deleted tenant preset (the inverse of delete's tombstone). */
export function useRestorePreset(nodeId?: string) {
  const invalidate = useInvalidatePresets();
  return useMutation({
    mutationFn: async ({ presetId, nodeId: perCall }: { presetId: string; nodeId?: string }) => {
      const target = resolveNodeId(perCall, nodeId);
      const response = await api.post<ApiResponse<NodePreset>>(
        `nodes/${target}/presets/${presetId}/restore`,
        {}
      );
      return response.data;
    },
    onSuccess: invalidate,
  });
}

/** Publish a new immutable platform preset version (platform admin only). */
export function usePublishPresetVersion(nodeId?: string) {
  const invalidate = useInvalidatePresets();
  return useMutation({
    mutationFn: async ({
      presetId,
      data,
      nodeId: perCall,
    }: {
      presetId: string;
      data: PublishPresetVersionInput;
      nodeId?: string;
    }) => {
      const target = resolveNodeId(perCall, nodeId);
      const response = await api.post<ApiResponse<NodePresetVersion>>(
        `nodes/${target}/presets/${presetId}/versions`,
        data
      );
      return response.data;
    },
    onSuccess: invalidate,
  });
}

/** Copy a system/platform preset into a new mutable tenant preset. */
export function useCopyPresetToTenant(nodeId?: string) {
  const invalidate = useInvalidatePresets();
  return useMutation({
    mutationFn: async ({
      presetId,
      data,
      nodeId: perCall,
    }: {
      presetId: string;
      data?: CopyPresetInput;
      nodeId?: string;
    }) => {
      const target = resolveNodeId(perCall, nodeId);
      const response = await api.post<ApiResponse<NodePreset>>(
        `nodes/${target}/presets/${presetId}/copy`,
        data ?? {}
      );
      return response.data;
    },
    onSuccess: invalidate,
  });
}

/**
 * One node preset's configuration, for code that applies it outside a picker —
 * a block preset referencing it. A pinned `version` reads that immutable system
 * version; otherwise the current pointer (a tenant preset has no versions).
 */
export async function fetchNodePresetConfig(
  nodeId: string,
  ref: { presetId: string; version?: string | null }
): Promise<{
  presetId: string;
  version: string | null;
  origin: PresetOrigin;
  partial: boolean;
  configuration: Record<string, unknown>;
}> {
  if (ref.version) {
    const r = await api.get<ApiResponse<NodePresetVersion>>(
      `nodes/${nodeId}/presets/${ref.presetId}/versions/${ref.version}`
    );
    const v = r.data;
    return {
      presetId: v.presetId,
      version: v.version,
      origin: v.origin,
      partial: v.partial,
      configuration: v.configuration,
    };
  }
  const r = await api.get<ApiResponse<NodePreset>>(`nodes/${nodeId}/presets/${ref.presetId}`);
  const p = r.data;
  return {
    presetId: p.presetId,
    version: p.latestVersion ?? null,
    origin: p.origin,
    partial: p.partial,
    configuration: p.configuration,
  };
}
