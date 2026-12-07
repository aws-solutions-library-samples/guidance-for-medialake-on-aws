/**
 * TAMS store preview API hooks — play a store Source before any connector exists.
 *
 * Routes (media service, `connectors:create`):
 * - `GET media/tams/preview/{integrationId}/sources?label&limit&page`   the store's Sources
 * - `GET media/tams/preview/{integrationId}/{sourceRef}/window`          what the preview plays
 *
 * The player itself reads `media/tams/preview/{integrationId}/{sourceRef}/…` as a TAMS
 * store (see {@link previewSourceUrl}). Nothing here creates an asset or watches a source.
 */

import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { api, ApiError } from '@/shared/api';

/** What a preview plays (`…/window`). */
export interface PreviewWindow {
  /** The Source is still growing: the preview is a sliding live window. */
  live: boolean;
  /** The closed range that plays (TAMS notation), or `null` when it holds no media. */
  timerange: string | null;
  durationSeconds: number | null;
  /** How much media the Source holds, first start to last end. */
  spanSeconds: number | null;
  /** Set when the player cannot play it: the store describes none of the media and the
   * preview could not read it from the first segment either. */
  unplayable?: { code: string; message: string } | null;
}

/** One store Source in the preview list (the store's own fields, as TAMS names them). */
export interface PreviewSource {
  id: string;
  label?: string | null;
  description?: string | null;
  format?: string | null;
}

export interface PreviewSourcesPage {
  items: PreviewSource[];
  /** The opaque token of the next page, or `null` on the last one. */
  nextPage: string | null;
}

/** The page size of the preview Sources list (the route's maximum). */
export const PREVIEW_SOURCES_PAGE_SIZE = 50;

export const previewKeys = {
  all: ['connectors', 'preview'] as const,
  sources: (integrationId: string, label: string) =>
    [...previewKeys.all, 'sources', integrationId, label] as const,
  window: (integrationId: string, sourceRef: string) =>
    [...previewKeys.all, 'window', integrationId, sourceRef] as const,
};

/** The preview surface of one Source, API-base-relative (no leading slash). */
export function previewBasePath(integrationId: string, sourceRef: string): string {
  return `media/tams/preview/${encodeURIComponent(integrationId)}/${encodeURIComponent(sourceRef)}`;
}

/** What the player loads as TAMS: the Source on its preview surface. */
export function previewSourceUrl(integrationId: string, sourceRef: string): string {
  return `${previewBasePath(integrationId, sourceRef)}/sources/${encodeURIComponent(sourceRef)}`;
}

/** The `page` token a `Link: <…?page=TOKEN>; rel="next"` header names, or `null`. */
export function nextPageToken(link: string | null): string | null {
  if (!link) return null;
  const match = /<([^>]+)>\s*;\s*rel="?next"?/.exec(link);
  if (!match) return null;
  const query = match[1].split('?', 2)[1] ?? '';
  return new URLSearchParams(query).get('page');
}

function noRetryOnRefusal(failureCount: number, error: unknown): boolean {
  const status = ApiError.fromUnknown(error).status;
  if (status >= 400 && status < 500) return false;
  return failureCount < 2;
}

/** What a Source's preview plays. */
export function usePreviewWindow(
  integrationId: string | null | undefined,
  sourceRef: string | null | undefined
) {
  return useQuery({
    queryKey: previewKeys.window(integrationId ?? '', sourceRef ?? ''),
    queryFn: () =>
      api.get<PreviewWindow>(
        `${previewBasePath(integrationId as string, sourceRef as string)}/window`
      ),
    enabled: Boolean(integrationId && sourceRef),
    staleTime: 30 * 1000,
    retry: noRetryOnRefusal,
  });
}

/** The store's Sources, a page at a time, optionally filtered by `label`. */
export function usePreviewSources(integrationId: string | null | undefined, label: string) {
  const filter = label.trim();
  return useInfiniteQuery({
    queryKey: previewKeys.sources(integrationId ?? '', filter),
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }): Promise<PreviewSourcesPage> => {
      const params = new URLSearchParams();
      if (pageParam) params.set('page', pageParam);
      else {
        params.set('limit', String(PREVIEW_SOURCES_PAGE_SIZE));
        if (filter) params.set('label', filter);
      }
      const response = await api
        .raw()
        .get(`media/tams/preview/${encodeURIComponent(integrationId as string)}/sources?${params}`);
      const items = await response.json<PreviewSource[]>();
      return {
        items: Array.isArray(items) ? items : [],
        nextPage: nextPageToken(response.headers.get('link')),
      };
    },
    getNextPageParam: (last) => last.nextPage ?? undefined,
    enabled: Boolean(integrationId),
    staleTime: 30 * 1000,
    retry: noRetryOnRefusal,
  });
}
