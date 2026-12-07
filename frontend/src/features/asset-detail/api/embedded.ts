/**
 * Embedded (in-file) metadata reads — the two embedded shapes.
 *
 * ① `useAssetEmbedded` — one call, high-level view for ALL representations at
 *   their current versions (`GET /assets/{id}/embedded`): per rep,
 *   standards groups with counts + ★ key fields. The entire tab renders from
 *   this; full registries are NEVER loaded into the panel.
 * ② `useEmbeddedRegistry` — the paged searchable registry for the browser
 *   modal (`GET /assets/{id}/representations/{rep}/embedded?q=&cursor=`),
 *   fetched lazily on open.
 */

import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { assetDetailKeys } from './keys';

/** One standard's summary group on a representation (★ pins only). */
export interface EmbeddedGroup {
  standard: string;
  /** Total fields persisted for the standard (not just pins). */
  count: number;
  /** ★ key fields — user paths verbatim (never re-cased). */
  keyFields: Record<string, unknown>;
}

export interface EmbeddedRepSummary {
  repId: string;
  purposes: string[];
  file: { version: number; sizeBytes: number | null; structure: string | null };
  groups: EmbeddedGroup[];
}

interface RawEmbeddedGroup {
  standard?: string;
  count?: number;
  keyFields?: Record<string, unknown>;
  key_fields?: Record<string, unknown>;
}

interface RawRepSummary {
  repId?: string;
  rep_id?: string;
  purposes?: string[];
  file?: { version?: number; sizeBytes?: number | null; structure?: string | null };
  groups?: RawEmbeddedGroup[];
}

/** Fetch the one-call Embedded-tab summary for every representation. */
export function useAssetEmbedded(assetId: string | undefined) {
  return useQuery({
    queryKey: [...assetDetailKeys.detail(assetId ?? ''), 'embedded'],
    queryFn: async () => {
      const response = await api.get<ApiResponse<{ representations: RawRepSummary[] }>>(
        `assets/${encodeURIComponent(assetId!)}/embedded`
      );
      return (response.data?.representations ?? []).map(
        (raw): EmbeddedRepSummary => ({
          repId: raw.repId ?? raw.rep_id ?? '',
          purposes: raw.purposes ?? [],
          file: {
            version: raw.file?.version ?? 1,
            sizeBytes: raw.file?.sizeBytes ?? null,
            structure: raw.file?.structure ?? null,
          },
          groups: (raw.groups ?? []).map((group) => ({
            standard: group.standard ?? '',
            count: group.count ?? 0,
            keyFields: group.keyFields ?? group.key_fields ?? {},
          })),
        })
      );
    },
    enabled: !!assetId,
    staleTime: 60 * 1000,
  });
}

/** One registry row (flat field index entry). */
export interface RegistryItem {
  standard: string;
  path: string;
  value: string;
}

export interface RegistryPage {
  version: number;
  totalFields: number;
  groups: Array<{ standard: string; count: number }>;
  items: RegistryItem[];
  pagination: { nextCursor: string | null; hasMore: boolean; pageSize: number };
}

/**
 * Infinite registry pages for the browser modal (server-side `q`, cursor
 * paging via `getNextPageParam`, `version` defaults to current server-side).
 * Lazy — enabled on open. A query change re-keys and restarts from page one.
 */
export function useEmbeddedRegistry(
  assetId: string | undefined,
  repId: string | undefined,
  options: { q: string; version?: number | null },
  enabled: boolean
) {
  const { q, version } = options;
  return useInfiniteQuery({
    queryKey: [
      ...assetDetailKeys.detail(assetId ?? ''),
      'embedded-registry',
      repId ?? '',
      version ?? 'current',
      q,
    ],
    queryFn: async ({ pageParam }) => {
      const params = new URLSearchParams({ pageSize: '200' });
      if (q.trim()) params.set('q', q.trim());
      if (pageParam) params.set('cursor', pageParam);
      if (version != null) params.set('version', String(version));
      const response = await api.get<ApiResponse<RegistryPage>>(
        `assets/${encodeURIComponent(assetId!)}/representations/${encodeURIComponent(repId!)}/embedded?${params}`
      );
      return response.data;
    },
    initialPageParam: '' as string,
    getNextPageParam: (lastPage) =>
      lastPage?.pagination?.hasMore ? (lastPage.pagination.nextCursor ?? undefined) : undefined,
    enabled: !!assetId && !!repId && enabled,
    staleTime: 60 * 1000,
  });
}
