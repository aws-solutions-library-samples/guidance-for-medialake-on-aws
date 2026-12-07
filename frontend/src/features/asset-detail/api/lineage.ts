/**
 * Lineage traversal API
 *
 * Fetches the bounded derivation-tree walk from
 * `GET /entities/lineage/traverse`: vertices (representations,
 * node runs, pipeline runs) with depth annotations and edges
 * (PRODUCED_BY / CONSUMED / GENERATED / SPAWNED / HAS_STEP).
 *
 * Access honesty: unreadable vertices arrive as `{redacted: true}` stubs
 * with their edges intact — they must render as visibly locked
 * placeholders, never be dropped. `truncated: true` means more tree exists
 * beyond the depth/vertex budget — render an honest "more — expand" marker.
 */

import { useQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { assetDetailKeys } from './keys';

// Types (camelCase at the API boundary)

export type LineageDirection = 'upstream' | 'downstream' | 'both';

export type LineageVertexType = 'representation' | 'node_run' | 'pipeline_run';

export interface LineageVertexProperties {
  representationId?: string;
  assetId?: string;
  nodeRunId?: string;
  nodeId?: string;
  nodeVersion?: string;
  status?: string;
  /** Event-derived timestamps, never recomputed. */
  startedAt?: string;
  completedAt?: string;
  pipelineRunId?: string;
  pipelineId?: string;
  isTest?: boolean;
  [key: string]: unknown;
}

export interface LineageVertex {
  vertexId: string;
  vertexType: LineageVertexType;
  depth: number;
  redacted: boolean;
  direction?: 'upstream' | 'downstream';
  properties?: LineageVertexProperties;
}

export interface LineageEdge {
  from: string;
  to: string;
  label: string; // PRODUCED_BY | CONSUMED | GENERATED | SPAWNED | HAS_STEP
}

export interface LineageTraversal {
  seedRepresentationId: string;
  direction: LineageDirection;
  depth: number;
  maxDepthReached: number;
  truncated: boolean;
  vertices: LineageVertex[];
  edges: LineageEdge[];
}

// Query

export interface LineageTraversalParams {
  representationId: string;
  direction?: LineageDirection;
  depth?: number;
  pageSize?: number;
  includeTest?: boolean;
}

export async function fetchLineageTraversal(
  params: LineageTraversalParams
): Promise<LineageTraversal> {
  const search = new URLSearchParams({ representationId: params.representationId });
  if (params.direction) search.set('direction', params.direction);
  if (params.depth) search.set('depth', String(params.depth));
  if (params.pageSize) search.set('pageSize', String(params.pageSize));
  if (params.includeTest) search.set('includeTest', 'true');

  const response = await api.get<ApiResponse<LineageTraversal>>(
    `entities/lineage/traverse?${search.toString()}`
  );
  return response.data;
}

/** Query key: hangs off the owning asset's canonical detail key. */
export function lineageQueryKey(assetId: string, params: LineageTraversalParams) {
  return [
    ...assetDetailKeys.detail(assetId),
    'lineage',
    params.representationId,
    params.direction ?? 'upstream',
    params.depth ?? 3,
  ] as const;
}

/**
 * Hook: bounded lineage traversal seeded on one representation.
 *
 * Expand-on-demand: the explorer re-queries with a larger depth or a new
 * seed rather than ever fetching the world.
 */
export function useLineageTraversal(
  assetId: string | undefined,
  params: LineageTraversalParams | undefined,
  options?: { enabled?: boolean }
) {
  return useQuery({
    queryKey: lineageQueryKey(assetId ?? '', params ?? { representationId: '' }),
    queryFn: () => fetchLineageTraversal(params!),
    enabled: Boolean(assetId && params?.representationId) && (options?.enabled ?? true),
    staleTime: 60 * 1000,
    retry: false,
  });
}
