/**
 * Titles for the assets an Activity page names (rows name the
 * related object). Activity stores asset ids only; one cached `GET /assets/{id}` per
 * distinct asset on the page fills the title in. A failed or forbidden read leaves
 * the id, so the row still says which asset it was.
 */
import { useQueries } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';

/** At most this many distinct assets are looked up for one page of Activity. */
export const MAX_ASSET_TITLE_LOOKUPS = 25;

export function assetTitleQueryKey(assetId: string) {
  return ['entities', 'activity', 'asset-title', assetId] as const;
}

export function useAssetTitles(assetIds: readonly string[]): Record<string, string> {
  const unique = [...new Set(assetIds.filter(Boolean))].slice(0, MAX_ASSET_TITLE_LOOKUPS);
  const results = useQueries({
    queries: unique.map((assetId) => ({
      queryKey: assetTitleQueryKey(assetId),
      queryFn: async ({ signal }: { signal?: AbortSignal }) => {
        const response = await api.get<ApiResponse<{ title?: string | null }>>(
          `assets/${encodeURIComponent(assetId)}`,
          { signal }
        );
        return response.data?.title ?? null;
      },
      staleTime: 10 * 60 * 1000,
      retry: false,
    })),
  });
  const titles: Record<string, string> = {};
  unique.forEach((assetId, index) => {
    const title = results[index]?.data;
    if (typeof title === 'string' && title.trim()) titles[assetId] = title;
  });
  return titles;
}
