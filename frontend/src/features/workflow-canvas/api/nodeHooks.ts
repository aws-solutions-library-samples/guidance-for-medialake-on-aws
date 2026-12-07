/**
 * Node Service React Query Hooks
 *
 * Hooks for fetching node definitions, versions, and checking updates
 * from the Nodes Service API (GET /nodes/*).
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse, ApiListResponse } from '@/shared/api';
import { nodeKeys } from './nodeKeys';
import type {
  NodeSummary,
  NodeVersion,
  VersionSummary,
  NodeFilters,
  CheckUpdatesRequest,
  OutdatedNodeInfo,
  UpdateNodeLifecycleRequest,
} from './nodeTypes';

const FIVE_MINUTES = 5 * 60 * 1000;

// List Hooks

/** Page size requested per round trip when the caller does not pick one. */
const NODE_CATALOG_PAGE_SIZE = 100;

/**
 * Upper bound on pages walked in one call. Purely a runaway guard: at 100 items
 * a page this is 5000 nodes, far beyond any real catalog. It exists so a backend
 * that kept returning a cursor could never spin the palette forever.
 */
const NODE_CATALOG_MAX_PAGES = 50;

/**
 * Fetch the WHOLE node catalog, following the cursor, with optional filters.
 *
 * `GET /nodes` is cursor-paginated and defaults to 50 items. This hook used to
 * make a single request and return `data.items`, so once the shipped catalog
 * crossed 50 entries everything past position 50 became invisible to the entire
 * frontend at once — the palette, the canvas's catalog lookup, the replay canvas
 * and the preset page all read through here. The symptom was not an error but
 * absence: nodes missing from the palette, and edges that render without their
 * node definition.
 *
 * Every caller wants the full catalog, so the paging happens here rather than in
 * six places. The alternative — asking for a page big enough to cover today's
 * catalog — is the same bug with a later trigger date.
 *
 * A caller that passes `nextCursor` is driving pagination itself and gets exactly
 * the one page it asked for.
 */
export function useNodes(filters?: NodeFilters) {
  return useQuery({
    queryKey: filters ? nodeKeys.list(filters) : nodeKeys.lists(),
    queryFn: async () => {
      const buildUrl = (cursor?: string) => {
        const params = new URLSearchParams();
        if (filters?.category) params.set('category', filters.category);
        if (filters?.search) params.set('search', filters.search);
        if (filters?.deprecated !== undefined) params.set('deprecated', String(filters.deprecated));
        if (filters?.includeDeprecated !== undefined)
          params.set('include_deprecated', String(filters.includeDeprecated));
        params.set('pageSize', String(filters?.pageSize ?? NODE_CATALOG_PAGE_SIZE));
        if (cursor) params.set('cursor', cursor);

        const qs = params.toString();
        return qs ? `nodes?${qs}` : 'nodes';
      };

      const first = await api.get<ApiListResponse<NodeSummary>>(buildUrl(filters?.nextCursor));
      const items = [...first.data.items];

      // The caller asked for one specific page; hand back exactly that.
      if (filters?.nextCursor) return items;

      let cursor = first.data.pagination?.nextCursor ?? null;
      let pages = 1;
      while (cursor && pages < NODE_CATALOG_MAX_PAGES) {
        const next = await api.get<ApiListResponse<NodeSummary>>(buildUrl(cursor));
        items.push(...next.data.items);
        cursor = next.data.pagination?.nextCursor ?? null;
        pages += 1;
      }
      return items;
    },
    staleTime: FIVE_MINUTES,
  });
}

// Detail Hooks

/** Fetch the latest version of a node definition. */
export function useNode(nodeId: string) {
  return useQuery({
    queryKey: nodeKeys.detail(nodeId),
    queryFn: async () => {
      const response = await api.get<ApiResponse<NodeVersion>>(`nodes/${nodeId}`);
      return response.data;
    },
    enabled: !!nodeId,
    staleTime: FIVE_MINUTES,
  });
}

/** Fetch a specific version of a node definition. */
/**
 * Fetch a node version, falling back to the node's LATEST when no version is
 * pinned. A pipeline authored without `version` (any programmatic author —
 * only the canvas sends `__version`) otherwise dead-ended every settings
 * dialog on the graph. The backend now pins the version at create/update, so
 * this is the compatibility path for pipelines saved before that.
 */
export function useNodeVersion(nodeId: string, version: string) {
  const { data: versions } = useNodeVersions(version ? '' : nodeId);
  const effectiveVersion = version || versions?.[0]?.version || '';

  return useQuery({
    ...nodeVersionQueryOptions(nodeId, effectiveVersion),
    enabled: !!nodeId && !!effectiveVersion,
  });
}

/**
 * The API camelizes responses but keeps every `default` object as served, because a
 * parameter's default is a value whose keys are data. `compute.default` is sizing, not
 * a value, so it arrives as `memory_mb`/`timeout_seconds` and the panel read nothing
 * ("Background · 0 MB", no node time limit). Its keys are camelized here.
 */
export function withCamelComputeDefault<T extends { compute?: unknown }>(version: T): T {
  const compute = version?.compute as { default?: Record<string, unknown> } | null | undefined;
  if (!compute?.default) return version;
  const camel = Object.fromEntries(
    Object.entries(compute.default).map(([k, v]) => [
      k.replace(/_([a-z])/g, (_, c: string) => c.toUpperCase()),
      v,
    ])
  );
  return { ...version, compute: { ...compute, default: camel } };
}

/**
 * The query for one node version, shared by `useNodeVersion` and the update flow,
 * which fetches a target version with `queryClient.fetchQuery` before staging it.
 */
export function nodeVersionQueryOptions(nodeId: string, version: string) {
  return {
    queryKey: nodeKeys.custom('version', nodeId, version),
    queryFn: async () => {
      const response = await api.get<ApiResponse<NodeVersion>>(
        `nodes/${nodeId}/versions/${version}`
      );
      return withCamelComputeDefault(response.data);
    },
    staleTime: FIVE_MINUTES,
  };
}

/** Fetch all versions of a node, sorted newest first. */
export function useNodeVersions(nodeId: string) {
  return useQuery({
    queryKey: nodeKeys.custom('versions', nodeId),
    queryFn: async () => {
      const response = await api.get<ApiListResponse<VersionSummary>>(`nodes/${nodeId}/versions`);
      return response.data.items;
    },
    enabled: !!nodeId,
    staleTime: FIVE_MINUTES,
  });
}

// Mutation Hooks

/** Batch check which nodes have newer versions available. */
export function useCheckNodeUpdates() {
  return useMutation({
    mutationFn: async (request: CheckUpdatesRequest) => {
      const response = await api.post<ApiResponse<OutdatedNodeInfo[]>>(
        'nodes/check-updates',
        request
      );
      return response.data;
    },
  });
}

/**
 * Deprecate / un-deprecate a catalog node (admin-only).
 *
 * PATCH /nodes/{nodeId} with `{ deprecated, deprecationMessage? }`.
 * Invalidates node list and detail caches on success.
 */
export function useUpdateNodeLifecycle() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ nodeId, data }: { nodeId: string; data: UpdateNodeLifecycleRequest }) => {
      const response = await api.patch<ApiResponse<NodeSummary>>(`nodes/${nodeId}`, data);
      return response.data;
    },
    onSuccess: (_data, { nodeId }) => {
      void queryClient.invalidateQueries({ queryKey: nodeKeys.lists() });
      void queryClient.invalidateQueries({ queryKey: nodeKeys.detail(nodeId) });
    },
  });
}

/**
 * Delete a catalog node (admin-only).
 *
 * DELETE /nodes/{nodeId}; pass `force: true` to bypass the in-use guard
 * (`?force=true`, audit recorded server-side). A 409 with code
 * `NODE_010_IN_USE` is thrown when the node is used by deployed pipelines
 * and `force` is not set — the usage count rides in `error.details`.
 */
export function useDeleteNode() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ nodeId, force }: { nodeId: string; force?: boolean }) => {
      const url = force ? `nodes/${nodeId}?force=true` : `nodes/${nodeId}`;
      await api.delete(url);
    },
    onSuccess: (_data, { nodeId }) => {
      void queryClient.invalidateQueries({ queryKey: nodeKeys.lists() });
      void queryClient.removeQueries({ queryKey: nodeKeys.detail(nodeId) });
    },
  });
}
