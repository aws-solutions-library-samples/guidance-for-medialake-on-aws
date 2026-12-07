/**
 * Asset-centric relationship graph feed.
 *
 * `GET /entities/assets/{id}/graph?depth=1&kinds=` — nodes + labeled edges for
 * the ⊞ modal; fetched lazily (enabled on open) and re-queried per kind filter.
 */

import { useQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { assetDetailKeys } from './keys';

export interface GraphNode {
  id: string;
  kind: 'asset' | 'entity' | 'segment' | string;
  name?: string | null;
  properties?: Record<string, unknown>;
}

export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  label: string;
  timeAnchored?: boolean;
  range?: Record<string, unknown> | null;
  confidence?: number | null;
}

export interface AssetGraph {
  assetId: string;
  depth: number;
  nodes: GraphNode[];
  edges: GraphEdge[];
}

/** Lazily fetch the 1-hop asset graph; `kinds` narrows node types server-side. */
export function useAssetGraph(assetId: string | undefined, kinds: string[], enabled: boolean) {
  const kindsParam = kinds.length > 0 ? kinds.join(',') : 'asset,entity,segment';
  return useQuery({
    queryKey: [...assetDetailKeys.detail(assetId ?? ''), 'graph', kindsParam],
    queryFn: async () => {
      const response = await api.get<ApiResponse<AssetGraph>>(
        `entities/assets/${encodeURIComponent(assetId!)}/graph?depth=1&kinds=${encodeURIComponent(kindsParam)}`
      );
      return response.data;
    },
    enabled: !!assetId && enabled,
    staleTime: 60 * 1000,
  });
}
