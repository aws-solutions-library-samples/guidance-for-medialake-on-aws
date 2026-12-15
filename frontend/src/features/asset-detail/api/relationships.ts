/**
 * Cross-asset relationships — both directions.
 *
 * `GET /assets/{id}/relationships?direction=outgoing|incoming` returns typed
 * edges; the Related tab composes its sections from the two reads (derivation
 * edges split by direction, everything else is a "linked asset").
 */

import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { assetDetailKeys } from './keys';

/** How many incoming edges one page carries (the server caps a page at 500). */
export const INCOMING_RELATIONSHIPS_PAGE_SIZE = 100;

/** One cross-asset edge, direction explicit via source/target. */
export interface AssetRelationship {
  sourceAssetId: string;
  targetAssetId: string;
  type: string;
  metadata: Record<string, unknown>;
  /** The edge's identity — what its events carry. */
  relationshipId?: string;
  /**
   * The document that owns a producer-owned set's edge (`edl:{asset id}`); absent on a
   * hand-made link.
   */
  producer?: string;
  /** The title of the asset at the OTHER end of this read; absent when that asset is gone. */
  counterpartName?: string;
}

interface RelationshipsResponse {
  relationships: AssetRelationship[];
  /** Incoming reads page; `null` (or absent, outgoing) means nothing more. */
  nextCursor?: string | null;
}

async function fetchOutgoingRelationships(assetId: string): Promise<AssetRelationship[]> {
  const response = await api.get<ApiResponse<RelationshipsResponse>>(
    `assets/${encodeURIComponent(assetId)}/relationships?direction=outgoing`
  );
  return response.data?.relationships ?? [];
}

async function fetchIncomingPage(assetId: string, cursor: string): Promise<RelationshipsResponse> {
  const params = new URLSearchParams({
    direction: 'incoming',
    limit: String(INCOMING_RELATIONSHIPS_PAGE_SIZE),
  });
  if (cursor) params.set('cursor', cursor);
  const response = await api.get<ApiResponse<RelationshipsResponse>>(
    `assets/${encodeURIComponent(assetId)}/relationships?${params}`
  );
  return response.data ?? { relationships: [], nextCursor: null };
}

/** The asset's outgoing edges: bounded by what the asset itself declares. */
export function useOutgoingRelationships(assetId: string | undefined) {
  return useQuery({
    queryKey: [...assetDetailKeys.detail(assetId ?? ''), 'relationships', 'outgoing'],
    queryFn: () => fetchOutgoingRelationships(assetId!),
    enabled: !!assetId,
    staleTime: 30 * 1000,
  });
}

/**
 * The asset's incoming edges, one page at a time. A live source gains one incoming
 * DERIVED_FROM per derived asset for as long as it is watched, so the Related tab
 * reads a page and follows the cursor on request instead of reading them all.
 */
export function useIncomingRelationships(assetId: string | undefined) {
  return useInfiniteQuery({
    queryKey: [...assetDetailKeys.detail(assetId ?? ''), 'relationships', 'incoming'],
    queryFn: ({ pageParam }) => fetchIncomingPage(assetId!, pageParam),
    initialPageParam: '' as string,
    getNextPageParam: (lastPage) => lastPage.nextCursor ?? undefined,
    enabled: !!assetId,
    staleTime: 30 * 1000,
  });
}
