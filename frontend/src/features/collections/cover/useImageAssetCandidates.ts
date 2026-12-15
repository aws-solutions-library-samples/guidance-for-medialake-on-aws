/** Caller-visible image assets for the cover picker, through `POST search` (the asset listing). */

import { useQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import { buildContentSearchBody } from '@/features/search/api';
import type { SearchResponse } from '@/features/search/types';

export const COVER_CANDIDATE_PAGE_SIZE = 24;

export interface CoverAssetCandidate {
  assetId: string;
  title: string;
  thumbnailPath: string | null;
}

export function useImageAssetCandidates(search: string, enabled: boolean) {
  return useQuery<CoverAssetCandidate[]>({
    queryKey: ['collections', 'cover-asset-candidates', search.trim()] as const,
    enabled,
    queryFn: async ({ signal }) => {
      const body = buildContentSearchBody(
        { query: search.trim(), facetValues: { 'asset.assetType': ['image'] } },
        { field: 'relevance', order: 'desc' },
        COVER_CANDIDATE_PAGE_SIZE,
        { types: ['asset'] }
      );
      const response = await api.post<{ data: SearchResponse }>('search', body, { signal });
      return response.data.items.flatMap((item) =>
        item.documentKind === 'asset' && item.assetId
          ? [
              {
                assetId: item.assetId,
                title: item.title || item.assetId,
                thumbnailPath: item.thumbnailPath ?? null,
              },
            ]
          : []
      );
    },
    retry: false,
    staleTime: 30 * 1000,
  });
}
