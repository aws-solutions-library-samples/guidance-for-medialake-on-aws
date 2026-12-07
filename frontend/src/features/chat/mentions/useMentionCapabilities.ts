/**
 * Mention capabilities data plane.
 *
 * Fetches the **INTRINSIC** capabilities document — `GET schemas/capabilities`
 * with NO `?effective` query param, because mentions are not an authorization
 * surface: the document exposes type/key structure to any
 * `schemas:read` caller and resolvers enforce read access on the actual data at
 * resolution time. (Contrast with the asset-detail panel, which fetches the
 * `?effective=true` variant to gate edit affordances.)
 *
 * **Browser refresh strategy:** EventBridge cannot reach a
 * browser, so freshness is TTL + refetch-on-focus. The server sends
 * `Cache-Control: max-age=60` with an ETag; the browser HTTP cache handles
 * `If-None-Match`/304 revalidation transparently, and React Query's `staleTime`
 * is aligned to the same 60s so a focus refetch at most re-issues the cheap,
 * cache-validated request.
 */

import { useQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import type { CapabilitiesDocument } from './types';

/** Matches the server `Cache-Control: max-age=60` on the intrinsic document. */
export const MENTION_CAPABILITIES_STALE_MS = 60 * 1000;

/** Query key for the intrinsic capabilities document (mention composer). */
export const mentionCapabilitiesKey = ['schemas', 'capabilities', { effective: false }] as const;

/**
 * Fetch and cache the intrinsic capabilities document for the mention composer.
 *
 * The browser cache serves 304 revalidations via the ETag; React Query keeps
 * the document fresh for {@link MENTION_CAPABILITIES_STALE_MS} and refetches on
 * window focus (the browser refresh path — there is no push channel).
 */
export function useMentionCapabilities() {
  return useQuery({
    queryKey: mentionCapabilitiesKey,
    queryFn: async () => {
      const response = await api.get<ApiResponse<CapabilitiesDocument>>('schemas/capabilities');
      return response.data;
    },
    staleTime: MENTION_CAPABILITIES_STALE_MS,
    refetchOnWindowFocus: true,
  });
}
