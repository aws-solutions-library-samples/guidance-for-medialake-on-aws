/**
 * A view's published version history — the side panel's rollback targets.
 *
 * `GET /entity-views/{id}/versions`, bodies excluded server-side. Hand-written like its
 * siblings: this is a read-only sub-collection with no create/update/delete of its own, so
 * `createResourceHooks` would generate five hooks for one useful query.
 *
 * ## `isCurrent` is the server's answer, not the maximum
 *
 * A rollback re-promotes a prior version WITHOUT minting a new one, so after one rollback
 * the live version is not the highest number in the list. The server computes `isCurrent`
 * against the ACTIVE pointer for exactly that reason, and the client must not re-derive it
 * — a panel that assumed "current = max" would offer "roll back" to the version readers are
 * already being served.
 */

import { useQuery } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import type { GenerationProvenance } from './overview';

/** One published version, without its definition body. */
export interface ViewVersionEntry {
  version: number;
  /** The server's answer, computed against the live ACTIVE pointer. Never re-derive it. */
  isCurrent: boolean;
  scope: string | null;
  schemaVersion: string | null;
  createdAt: string | null;
  createdBy: string | null;
  /** The draft's authorship trail, carried onto the version row so it survives publish. */
  editors: string[];
  generationProvenance: GenerationProvenance;
  sourceTemplate: string | null;
  sourceVersion: string | null;
}

interface ViewVersionsResponse {
  entityTypeId: string;
  items: ViewVersionEntry[];
  count: number;
}

export const viewVersionKeys = {
  all: ['entity-views', 'versions'] as const,
  detail: (entityTypeId: string) => ['entity-views', 'versions', entityTypeId] as const,
};

/**
 * One type's version history.
 *
 * `enabled` is the caller's, because the panel only asks when it is open on a type that has
 * history — a draft-only view has no versions and asking would be a request whose answer is
 * already known.
 */
export function useViewVersions(entityTypeId: string, options?: { enabled?: boolean }) {
  return useQuery<ViewVersionsResponse>({
    queryKey: viewVersionKeys.detail(entityTypeId),
    enabled: (options?.enabled ?? true) && entityTypeId !== '',
    queryFn: async () => {
      const response = await api.get<ApiResponse<ViewVersionsResponse>>(
        `entity-views/${encodeURIComponent(entityTypeId)}/versions`
      );
      return response.data;
    },
    staleTime: 0,
  });
}
