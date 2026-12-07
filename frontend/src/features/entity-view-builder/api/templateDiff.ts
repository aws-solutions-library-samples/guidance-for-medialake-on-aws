/**
 * Template drift: currency, the view-level diff, and the re-adopt decision.
 *
 * One read — `GET /entity-views/{id}/template-diff` — because those are one question an
 * admin asks once: *is my view behind, what would taking the update change, and may I take
 * it?*
 *
 * ## The client derives none of it
 *
 * Not the diff (it would need the release body, the tenant's active definition, the
 * section-matching rule and the leaf walk — {@link ../../../../..} the whole of
 * `domain/view_diff.py` shipped twice in two languages), and not the decision. `reAdopt`
 * arrives with `available` and, when it is false, the ONE obstacle to name. A local
 * predicate here would be a second copy of an ordering the server documents as its
 * specification.
 *
 * ## Re-adopt is a Templates IMPORT, run as the user
 *
 * This module does not perform it: {@link useReAdoptTemplate} submits the import through
 * the Templates feature's own hooks with the operator's token. Two reasons, both structural:
 *
 * 1. The import job freezes the caller's permissions and re-authorizes every destination
 *    write as them. A relay through `views_api` would have to fabricate a service actor
 *    holding `entity-views:create`/`publish` — the pattern AR11/AR34 removed.
 * 2. Templates owns the lineage record that drives currency. A local write would leave
 *    lineage pinned to the old version, and this surface would report "update available"
 *    forever.
 *
 * ## Absent is not empty
 *
 * `diff` is OMITTED when the release body could not be read, and empty when the two
 * documents agree. Rendering an unreadable release as "nothing would change" beside an
 * offered re-adopt is the exact false-reassurance this vocabulary exists to prevent, so the
 * type keeps `diff` optional and every consumer branches on presence.
 */

import { useEffect } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import { useSubmitImport } from '@/features/templates/api/imports';
import { useImportJob } from '@/features/templates/api/jobs';
import type { ImportJob } from '@/features/templates/types';
import { logger } from '@/utils/logger';
import type { SourceUpdateAvailability } from './overview';
import { viewOverviewKeys } from './overview';
import { viewDraftKeys } from './drafts';

/** What kind of thing changed, in the editor's own words (`domain/view_diff.py`). */
export type DiffEntryKind = 'section' | 'binding' | 'option';

/** Named from the TENANT's point of view: `removed` is what taking the update would cost. */
export type DiffEntryChange = 'added' | 'removed' | 'changed';

export interface TemplateDiffEntry {
  kind: DiffEntryKind;
  change: DiffEntryChange;
  /** Dotted path into the tenant's own definition (`sections.2.component`). */
  path: string;
  /** What the editor calls it — a section title, a field reference, an option key. */
  label: string;
  /** The owning section's id, or `#index` for an id-less section. Empty at the root. */
  section?: string;
  /** The upstream value. Absent for a removal. */
  theirs?: string;
  /** The tenant's current value. Absent for an addition. */
  mine?: string;
}

/** Every change member is present with a zero — a caller must not guard for absence. */
export interface TemplateDiffCounts {
  added: number;
  removed: number;
  changed: number;
}

export interface TemplateDiff {
  entries: TemplateDiffEntry[];
  counts: TemplateDiffCounts;
}

/** Currency for one view. Optional fields are ABSENT, never null (see the route). */
export interface SourceCurrencyDetail {
  currency: SourceUpdateAvailability;
  plane?: string;
  entryId?: string;
  importedVersion?: string;
  newestVersion?: string;
}

/** Why re-adopt is refused. One reason: an admin can only clear the first obstacle. */
export type ReAdoptReasonKey =
  | 'noLineage'
  | 'alreadyCurrent'
  | 'sourceDeprecated'
  | 'sourceUnavailable'
  | 'currencyUnknown'
  | 'draftInProgress'
  | 'unsupportedSourcePlane'
  /** The release body could not be read, so the offer is unverified. */
  | 'releaseUnreadable'
  /** A platform seed: its updates arrive by deployment, and a tenant create is fenced. */
  | 'platformScopeSource'
  /** The release declares values only a person can supply (the wizard's job). */
  | 'variablesRequired';

export interface ReAdoptDecision {
  available: boolean;
  reasonKey?: ReAdoptReasonKey;
  /** The import coordinates. Present only when available — no usable target on a refusal. */
  plane?: string;
  entryId?: string;
  version?: string;
  /**
   * Template variable values the server resolved from the release body, to be submitted
   * verbatim with the import. Present (possibly empty) whenever `available` — an empty
   * object means "this release declares none", which is a different fact from an absent
   * key, and the difference decides whether the import can succeed.
   */
  variables?: Record<string, string>;
}

/** Which of the tenant's two documents the diff compared. Named by the server, not derived. */
export type DiffComparand = 'active' | 'draft' | 'none';

export interface TemplateDiffResponse {
  entityTypeId: string;
  comparand: DiffComparand;
  currency: SourceCurrencyDetail;
  reAdopt: ReAdoptDecision;
  hasDraft: boolean;
  /** Absent when the release body was unreadable. Empty entries = the documents agree. */
  diff?: TemplateDiff;
}

export const templateDiffKeys = {
  all: ['entity-views', 'template-diff'] as const,
  detail: (entityTypeId: string) => [...templateDiffKeys.all, entityTypeId] as const,
};

/**
 * Currency, diff and decision for one type.
 *
 * `staleTime: 0` and enabled only while the panel is open on a row: the answer depends on
 * the catalog's current state and on the tenant's own draft, both of which move without
 * this client's involvement — and a cached "update available" that was taken five minutes
 * ago would offer an import of a release the tenant already holds.
 */
export function useTemplateDiff(entityTypeId: string, options?: { enabled?: boolean }) {
  return useQuery<TemplateDiffResponse>({
    queryKey: templateDiffKeys.detail(entityTypeId),
    enabled: (options?.enabled ?? true) && Boolean(entityTypeId),
    queryFn: async () => {
      const response = await api.get<ApiResponse<TemplateDiffResponse>>(
        `entity-views/${encodeURIComponent(entityTypeId)}/template-diff`
      );
      return response.data;
    },
    staleTime: 0,
  });
}

/**
 * Run the re-adopt: a fresh Templates import of the named release, as the current user.
 *
 * The hook is built from the coordinates the server returned rather than from anything
 * derived here, and it is inert until they are present — a disabled re-adopt ships no
 * target, so there is nothing to submit.
 *
 * `variables: {}` is correct rather than lazy: entity-view seeds declare no template
 * variables, and passing values the release does not declare is what the import route
 * refuses. If a future archetype declares any, this call has to grow the wizard that
 * collects them — which is why the empty object is written out here instead of omitted.
 */
export function useReAdoptTemplate(decision: ReAdoptDecision) {
  const plane = decision.plane === 'package' ? 'package' : 'resource';
  const submit = useSubmitImport(plane, decision.entryId ?? '', decision.version ?? null);
  return {
    ...submit,
    /** Guarded so a refusal cannot be submitted even if a caller forgets to disable it. */
    submit: () => {
      if (!isSubmittable(decision)) {
        logger.warn('[ViewsManagement] re-adopt attempted without a target');
        return Promise.reject(new Error('re-adopt is not available'));
      }
      // The server resolved these from the release body, and they are the SAME values
      // the diff was computed with — so the document the admin was shown is the document
      // the import writes. `{}` is correct for a release that declares no variables and
      // is what the server sends for one; a release whose variables it could not resolve
      // is refused rather than submitted blind.
      return submit.mutateAsync(decision.variables ?? {});
    },
  };
}

/**
 * Whether a decision can actually be submitted.
 *
 * `available` alone is not enough: a decision is only usable with coordinates, and a
 * response missing them would otherwise render an enabled button labelled "Re-adopt v"
 * whose press can only fail. The check lives here, beside the submit it guards, and the
 * surface reads it for the button's enabled-ness so the two cannot disagree.
 */
export function isSubmittable(decision: ReAdoptDecision): boolean {
  return Boolean(decision.available && decision.entryId && decision.version);
}

/**
 * Watch a re-adopt import to settlement, and refresh what it changed.
 *
 * Polls the Templates job (`settled`, not `terminal` — a cancelled job can still land a
 * write) and, once it settles, invalidates the three reads whose answers the import moved:
 * the overview row (status, version, lineage, currency), this type's diff, and the RESOLVED
 * view, because a successful re-adopt changes what readers get on their next page open.
 *
 * Invalidation is keyed on settlement rather than on success: a job that failed halfway
 * still created rows, and a surface that only refreshed on success would show the state
 * before a partial import.
 */
export function useReAdoptWatcher(entityTypeId: string, jobId: string | null) {
  const queryClient = useQueryClient();
  const job = useImportJob(jobId);
  const settled = Boolean(job.data?.settled);
  // A FAILED READ is not an in-flight import. Without this the surface says
  // "importing… this page updates when it finishes" forever: `settled` stays false on
  // an error, so `isPolling` stays true, the settlement-keyed refresh never fires, and
  // the row keeps offering an update the import may already have taken. Same
  // never-false-flag rule this module's currency vocabulary is built on, one layer down.
  const unreadable = Boolean(jobId) && job.isError;

  useEffect(() => {
    if (!settled || !jobId) return;
    queryClient.invalidateQueries({ queryKey: viewOverviewKeys.all });
    queryClient.invalidateQueries({ queryKey: templateDiffKeys.detail(entityTypeId) });
    queryClient.invalidateQueries({ queryKey: viewDraftKeys.detail(entityTypeId) });
    queryClient.invalidateQueries({ queryKey: ['entity-views', 'resolve', entityTypeId] });
  }, [settled, jobId, entityTypeId, queryClient]);

  return {
    job: job.data ?? null,
    settled,
    unreadable,
    isPolling: Boolean(jobId) && !settled && !unreadable,
  };
}

/**
 * Did the import land the view?
 *
 * Read from the job's own state and counts, never recomputed from the resource rows — the
 * Templates domain owns the transition table and `partial_failed` is a real terminal
 * state that must not be announced as success. `completed` with no failures is the only
 * shape that gets the success message; everything else settled is reported as "check the
 * import", because a partially-landed import is exactly the case an admin must go and look
 * at rather than be reassured about.
 */
export function reAdoptSucceeded(job: ImportJob | null): boolean {
  if (!job?.settled) return false;
  return job.state === 'completed' && job.counts.failed === 0;
}
