/**
 * The management surface's read model, and the two lifecycle verbs it drives.
 *
 * Hand-written `useQuery`/`useMutation` over `api`, like its sibling `drafts.ts` and for
 * the same reason: `createResourceHooks` models a CRUD resource, and neither of these is
 * one. `GET /entity-views/overview` is a surface-shaped projection with no create/update/
 * delete, and archive/rollback are lifecycle verbs on a path `PATCH` cannot express.
 *
 * ## One request, not one per row
 *
 * The server folds four bounded reads into one row per entity TYPE — status, resolution
 * truth, lineage and the drift plane's flags. The drift work wrote the flag rows and explicitly
 * declined to join them onto the paginated list, recording that the management surface
 * would need "a projection rather than a fan-out of gets". This hook consumes that
 * projection; it must never grow a per-row detail read to fill a column.
 *
 * ## The nulls are load-bearing
 *
 * `checkedAt: null` means the drift plane has NEVER checked this view, which is a
 * different fact from "checked and clean" (an empty `flags` array WITH a timestamp). A
 * client that treated the two the same would render an unchecked view as healthy. Same for
 * `version: null` — no published version, not version zero.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import { logger } from '@/utils/logger';
import { viewDraftKeys } from './drafts';

/** The drift plane's conclusion vocabulary (`domain/view_drift.py`). */
export type ViewFlagKind =
  'stale-bindings' | 'type-deprecated' | 'type-removed' | 'workflow-missing' | 'unchecked';

/** Attention is the tenant admin's to act on; info is not (a platform seed, or unchecked). */
export type ViewFlagSeverity = 'attention' | 'info';

export interface ViewFlag {
  kind: ViewFlagKind;
  severity: ViewFlagSeverity;
  message: string;
  /** Present only where a number is the point — how many stale bindings. */
  count?: number | null;
}

/**
 * The lifecycle state of a type's TENANT view.
 *
 * Not the same question as {@link ConsumersSee}, and they disagree for two members:
 * `archived` resolves to the platform default, and `draft` resolves to the fallback.
 */
export type ViewLifecycleStatus = 'published' | 'draft' | 'platform-default' | 'archived' | 'none';

/** What a reader opening this type's page actually gets (the resolution ladder). */
export type ConsumersSee = 'this-view' | 'platform-default' | 'generic-fallback';

/** How the view came to exist. */
export type GenerationProvenance = 'blank' | 'template' | 'clone' | 'wizard' | 'ai';

/**
 * The currency of a view's source template, in the SURFACE's vocabulary — which is not the
 * Templates wire vocabulary (`domain/view_currency.py` owns the mapping).
 *
 * Six members, and the two that look redundant are the load-bearing ones:
 *
 * - `unavailable` vs `deprecated`: a retired source is a lifecycle fact about content this
 *   tenant holds ("stop building on this"); every other reason the source stopped resolving
 *   is a visibility decision the catalog refused to explain, and must stay undifferentiated.
 * - `unknown` vs `none`: `none` is a confident answer (locally authored — there is no
 *   source), `unknown` means the READ failed. They must never render the same, and neither
 *   may ever render as `current`.
 */
export type SourceUpdateAvailability =
  'current' | 'update-available' | 'deprecated' | 'unavailable' | 'none' | 'unknown';

/** One row of the management surface. */
export interface ViewOverviewItem {
  entityTypeId: string;
  displayName: string | null;
  /** `false` when a view row exists for a type the catalog has no record of. */
  typePresent: boolean;
  typeOrigin: string | null;
  status: ViewLifecycleStatus;
  consumersSee: ConsumersSee;
  /** The live published version. `null` = none, never zero. */
  version: number | null;
  draftNextVersion: number | null;
  /**
   * The draft's occ token, present iff a draft exists.
   *
   * NOT `draftNextVersion`, which is what a PUBLISH would mint. This is what a rebuild-accept
   * must present so it cannot silently overwrite a save the author made after the candidate was
   * built. Optional on the wire so a client running against a server that predates 6.2 reads
   * `undefined` and sends `null`, which the accept refuses rather than mis-applies.
   */
  draftRevision?: number | null;
  /**
   * Why the server says a rebuild is unavailable, or absent when it is available.
   *
   * One of `template` | `no-recipe` | `answers-unavailable` — the same vocabulary
   * ENTITYVIEW-042's `details.reason` uses, because it is the same decision. The surface renders
   * this rather than re-deriving it from `generationProvenance`: that fold and the rebuild
   * route's row selection are deliberately different, and two implementations of one rule
   * diverged in both directions.
   */
  rebuildRefusal?: string | null;
  hasDraft: boolean;
  platformVersion: number | null;
  versionCount: number;
  generationProvenance: GenerationProvenance;
  sourceTemplate: string | null;
  sourceVersion: string | null;
  sourceCurrency: SourceUpdateAvailability;
  flags: ViewFlag[];
  needsAttention: boolean;
  /** `null` = NEVER checked. Not the same as checked-and-clean. */
  checkedAt: string | null;
  /** `false` = the bindings were not judged. Silence, not a pass. */
  fieldSetResolved: boolean;
  /**
   * Saved wizard answers exist for this type — the `◔ Wizard in progress` chip and its
   * resume/discard pair.
   *
   * Deliberately NOT a member of {@link ViewFlag}: `flags` carries the drift plane's
   * STORED conclusions verbatim, and the server refuses to synthesize a second kind of
   * flag beside them. This is a fact about a row existing; the chip is this surface's
   * rendering of it.
   */
  wizardInProgress: boolean;
  /** When the answers were last saved. `null` when there are none. */
  wizardUpdatedAt: string | null;
  /** Who saved them — "resume" on someone else's abandoned answers has to say so. */
  wizardUpdatedBy: string | null;
}

interface ViewOverviewResponse {
  items: ViewOverviewItem[];
  count: number;
}

export const viewOverviewKeys = {
  all: ['entity-views', 'overview'] as const,
};

/**
 * Every entity type's view state, in one request.
 *
 * `staleTime: 0` because the surface is the place an admin comes to act: they archive a
 * view, roll one back, or publish from the editor, and then read this list to confirm what
 * readers now get. A cached answer would show them the state before their own change.
 */
export function useViewsOverview(options?: { enabled?: boolean }) {
  return useQuery<ViewOverviewResponse>({
    queryKey: viewOverviewKeys.all,
    enabled: options?.enabled ?? true,
    queryFn: async () => {
      const response = await api.get<ApiResponse<ViewOverviewResponse>>('entity-views/overview');
      return response.data;
    },
    staleTime: 0,
  });
}

/** What a lifecycle verb returns. */
export interface ViewLifecycleOutcome {
  entityTypeId: string;
  version?: number | null;
}

/**
 * Invalidate everything a lifecycle change makes stale.
 *
 * Three keys, and all three matter: the overview (this surface), the per-type record (the
 * editor may be open in another tab), and the RESOLVED view — because archiving or rolling
 * back changes what readers get on their next page open, and the reader's cache is keyed
 * separately from any of the management reads.
 */
function invalidateAfterLifecycle(
  queryClient: ReturnType<typeof useQueryClient>,
  entityTypeId: string
): void {
  queryClient.invalidateQueries({ queryKey: viewOverviewKeys.all });
  queryClient.invalidateQueries({ queryKey: viewDraftKeys.detail(entityTypeId) });
  queryClient.invalidateQueries({ queryKey: ['entity-views', 'resolve', entityTypeId] });
}

/**
 * Archive the published view (`POST /entity-views/{id}/archive`).
 *
 * This re-resolves the type to the platform default IMMEDIATELY — it is not a soft
 * hide. Version history survives, so the change is reversible through rollback, which is
 * why the surface can offer it without a destructive-action ceremony.
 */
export function useArchiveView() {
  const queryClient = useQueryClient();
  return useMutation<ViewLifecycleOutcome, Error, string>({
    mutationFn: async (entityTypeId) => {
      const response = await api.post<ApiResponse<ViewLifecycleOutcome>>(
        `entity-views/${encodeURIComponent(entityTypeId)}/archive`,
        {}
      );
      return response.data;
    },
    onSuccess: (_result, entityTypeId) => invalidateAfterLifecycle(queryClient, entityTypeId),
    onError: (error) => {
      logger.warn('[ViewsManagement] archive failed', { message: error.message });
    },
  });
}

export interface RollbackInput {
  entityTypeId: string;
  /** The version to re-promote. */
  version: number;
}

/**
 * Roll back to a prior version (`POST /entity-views/{id}/rollback`).
 *
 * The server REVALIDATES the target against today's schema before promoting it, so a
 * rollback can succeed and still land flagged — a stale target activates carrying
 * needs-attention rather than silently. That is why this invalidates the overview: the
 * flags column is part of the outcome, not just the version number.
 */
export function useRollbackView() {
  const queryClient = useQueryClient();
  return useMutation<ViewLifecycleOutcome, Error, RollbackInput>({
    mutationFn: async ({ entityTypeId, version }) => {
      const response = await api.post<ApiResponse<ViewLifecycleOutcome>>(
        `entity-views/${encodeURIComponent(entityTypeId)}/rollback`,
        { version }
      );
      return response.data;
    },
    onSuccess: (_result, { entityTypeId }) => invalidateAfterLifecycle(queryClient, entityTypeId),
    onError: (error) => {
      logger.warn('[ViewsManagement] rollback failed', { message: error.message });
    },
  });
}
