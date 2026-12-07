/**
 * Whole-draft regeneration: the candidate, its diff, and the accept.
 *
 * ## Why a candidate is a server ROW and not a response body
 *
 * The AC says a rebuild leaves the current draft and published versions untouched "until the
 * author acts". Holding the candidate in component state would mean the accept posts a
 * definition back — the one thing every creation path in this feature refuses, because
 * "AI-generated" has to be a fact about what the server did rather than a label a caller can
 * assert. It would also lose the candidate on a reload, mid-comparison.
 *
 * So the four hooks below map one-to-one onto four routes over one row: create it, read it,
 * promote it, drop it. Nothing here composes or edits a definition.
 *
 * ## The diff is the server's, recomputed on every read
 *
 * `diff` comes back with the candidate and is NOT cached across the author's own edits: the
 * query is `staleTime: 0` and the accept/discard mutations invalidate it, because the thing the
 * candidate is compared against is the draft, and the draft moves.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import { logger } from '@/utils/logger';
import { viewDraftKeys, type ViewDraftDetail } from './drafts';
import { viewOverviewKeys } from './overview';
import { isNotFound, type WizardGenerationProvenance } from './wizard';
import type { TemplateDiff } from './templateDiff';

/** What produced the candidate. The other provenances are refused, not rebuilt. */
export type RebuildSource = 'ai' | 'wizard';

/** Which document the diff is against. */
export type RebuildComparand = 'draft' | 'active';

export interface RebuildCandidate {
  entityTypeId: string;
  /** The candidate document, verbatim. */
  definition: Record<string, unknown>;
  source?: RebuildSource | string | null;
  comparedAgainst: RebuildComparand | string;
  createdAt?: string | null;
  createdBy?: string | null;
  /**
   * The server's diff against the current draft (or active body).
   *
   * ABSENT means there was nothing to compare against; EMPTY means identical. Those are
   * different facts — "the schema moved and your page does not need to" is a real answer — and
   * {@link RebuildCandidate.identical} is the boolean form so a surface need not know it.
   */
  diff?: TemplateDiff;
  identical: boolean;
  /** Present only on an AI rebuild. A deterministic re-plan has no model run to report. */
  generation?: WizardGenerationProvenance | null;
}

export interface AcceptRebuildInput {
  entityTypeId: string;
  /**
   * The DRAFT's revision as read. Required when a draft exists, refused when one does not.
   *
   * The candidate has no revision — it is generated, read, then accepted or discarded, never
   * edited. The row at risk is the draft this promotion overwrites, which is the whole hazard:
   * a candidate generated before an editor save must not silently discard the save.
   */
  revision?: number | null;
}

export const rebuildKeys = {
  all: ['entity-views', 'rebuild'] as const,
  detail: (entityTypeId: string) => ['entity-views', 'rebuild', entityTypeId] as const,
};

function rebuildPath(entityTypeId: string): string {
  return `entity-views/${encodeURIComponent(entityTypeId)}/rebuild`;
}

/**
 * The stored candidate, or `null` when there is none.
 *
 * A 404 is a legitimate answer — "no rebuild waiting" is the common case — so it maps to `null`
 * rather than surfacing as an error. `retry: false` because a 403 cannot be retried into a grant.
 * `staleTime: 0` because the diff it carries is against a draft the author is editing.
 *
 * `suppressGlobalError` because that 404 is the STEADY STATE, not a fault: most views have no
 * candidate, so without it every side-panel open reported `ENTITYVIEW-043` through the app's
 * global error channel — noise in exactly the place someone looks when chasing a real failure.
 * The error is still thrown and still handled here; it just is not announced globally.
 */
export function useRebuildCandidate(entityTypeId: string, options?: { enabled?: boolean }) {
  return useQuery<RebuildCandidate | null>({
    queryKey: rebuildKeys.detail(entityTypeId),
    enabled: (options?.enabled ?? true) && entityTypeId !== '',
    queryFn: async () => {
      try {
        const response = await api.get<ApiResponse<RebuildCandidate>>(rebuildPath(entityTypeId), {
          suppressGlobalError: true,
        });
        return response.data;
      } catch (error) {
        if (isNotFound(error)) return null;
        throw error;
      }
    },
    retry: false,
    staleTime: 0,
  });
}

/**
 * Rebuild from the current schema (`POST …/rebuild`). Writes a CANDIDATE and nothing else.
 *
 * Deliberately does NOT invalidate the draft or the overview: this request changes neither, and
 * invalidating them would make a read-only comparison look like an edit — a spinner over the
 * author's own draft at the moment they asked to look at an alternative.
 */
export function useCreateRebuild() {
  const queryClient = useQueryClient();
  return useMutation<RebuildCandidate, Error, string>({
    mutationFn: async (entityTypeId) => {
      const response = await api.post<ApiResponse<RebuildCandidate>>(rebuildPath(entityTypeId));
      return response.data;
    },
    onSuccess: (candidate) => {
      queryClient.setQueryData(rebuildKeys.detail(candidate.entityTypeId), candidate);
    },
    onError: (error) => {
      logger.warn('[ViewRebuild] rebuild failed', { message: error.message });
    },
  });
}

/**
 * Promote the candidate into the draft (`POST …/rebuild/accept`). THIS is "the author acts".
 *
 * On success the candidate is gone server-side, so its cache entry is SET to `null` rather than
 * invalidated: a refetch would 404 and the panel would flicker through an error state on the
 * happy path. The draft and the overview DO change and are invalidated.
 */
export function useAcceptRebuild() {
  const queryClient = useQueryClient();
  return useMutation<ViewDraftDetail, Error, AcceptRebuildInput>({
    mutationFn: async ({ entityTypeId, revision }) => {
      const response = await api.post<ApiResponse<ViewDraftDetail>>(
        `${rebuildPath(entityTypeId)}/accept`,
        { revision: revision ?? null }
      );
      return response.data;
    },
    onSuccess: (draft) => {
      queryClient.setQueryData(rebuildKeys.detail(draft.entityTypeId), null);
      queryClient.invalidateQueries({ queryKey: viewDraftKeys.detail(draft.entityTypeId) });
      queryClient.invalidateQueries({ queryKey: viewOverviewKeys.all });
    },
    onError: (error) => {
      logger.warn('[ViewRebuild] accept failed', { message: error.message });
    },
  });
}

/** Discard the candidate (`DELETE …/rebuild`). Destroys no view, no version and no draft. */
export function useDiscardRebuild() {
  const queryClient = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: async (entityTypeId) => {
      await api.delete(rebuildPath(entityTypeId));
    },
    onSuccess: (_result, entityTypeId) => {
      queryClient.setQueryData(rebuildKeys.detail(entityTypeId), null);
    },
    onError: (error) => {
      logger.warn('[ViewRebuild] discard failed', { message: error.message });
    },
  });
}
