/**
 * Upgrade API hooks — reconciling an installation's resources with a newer release.
 *
 * Addressed to the **installation** (`plane` + `entryId`), not to the job that installed
 * it: shared resources may have been created by another installation's job, and jobs
 * expire. A conflict resolution stays addressed to the parked upgrade *job*.
 *
 * Three things this file deliberately does not do, each because doing it would move a
 * decision the server owns onto the client:
 *
 * 1. **It computes no dispositions and no availability.** Every `disposition`,
 *    `reversible` flag and `availableChoices` list is rendered as returned. A
 *    local copy of "may this resource take `take_theirs`" would be a second
 *    implementation of a rule whose failure mode is destroying a tenant edit that
 *    cannot be restored.
 * 2. **It never resolves "latest".** The submit sends the exact `toVersion` the user
 *    previewed. Re-resolving would act on a release published between the preview and
 *    the click — and here the thing being acted on is a resource the tenant already
 *    depends on.
 * 3. **The preview is a mutation, not a query.** It is a `POST` that reads every
 *    affected resource from its destination, so it is neither cheap nor cacheable, and
 *    it must not fire on mount or refetch on focus: a user reading a diff should not
 *    have it change under them because a window regained focus.
 */
import { useMutation, useQueryClient } from '@tanstack/react-query';

import { api } from '@/shared/api';

import type { ImportJob, UpdateChoice, UpdatePlan } from '../types';

import { installationKeys, installationPath } from './installations';
import { jobKeys, recordJobVersion } from './jobs';

/** Which installation an upgrade acts on. */
export interface InstallationAddress {
  plane: string;
  entryId: string;
}

const IMPORTS_PATH = 'templates/imports';

export interface PreviewUpdateInput {
  /** Omitted asks the server for the newest version this tenant may see. */
  toVersion?: string;
}

/**
 * Reconcile the tenant's live resources against a newer version. Persists nothing.
 *
 * A mutation so it fires only when asked. The plan it returns is the document the user
 * reads and, once submitted, the contract the server freezes — the submit recomputes it
 * server-side and refuses if anything material moved, which is what makes the round trip
 * safe rather than merely convenient.
 */
export function usePreviewUpdate(address: InstallationAddress) {
  return useMutation({
    mutationFn: async (input: PreviewUpdateInput = {}): Promise<UpdatePlan> => {
      const response = await api.post<{ data?: UpdatePlan }>(
        `${installationPath(address.plane, address.entryId)}/upgrade/preview`,
        input.toVersion ? { toVersion: input.toVersion } : {}
      );
      // The plan arrives flat and marked `preview`, mirroring the import preview. A
      // response with no `toVersion` is not a plan, whatever else it contains.
      const plan = response.data;
      if (!plan?.toVersion) throw new Error('Update preview response carried no plan');
      return plan;
    },
  });
}

export interface SubmitUpdateInput {
  /** Required — the exact version previewed, never "latest". */
  toVersion: string;
  /** Per-resource decisions for anything the preview reported as conflicted. */
  choices?: Record<string, UpdateChoice>;
}

/**
 * Start an update. Returns the **new** job, never the source one.
 *
 * The source job is untouched: it is a closed audit record, and the update is a
 * first-class job of its own. Both caches are invalidated because the tenant-wide strip
 * gains a running job while the source keeps its own state.
 */
export function useSubmitUpdate(address: InstallationAddress) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (input: SubmitUpdateInput): Promise<ImportJob> => {
      const response = await api.post<{ data?: ImportJob }>(
        `${installationPath(address.plane, address.entryId)}/upgrade`,
        { toVersion: input.toVersion, choices: input.choices ?? {} }
      );
      if (!response.data) throw new Error('Update response carried no job');
      return response.data;
    },
    onSuccess: (job) => {
      if (job.jobId) {
        recordJobVersion(job.jobId, job.version);
        queryClient.setQueryData(jobKeys.detail(job.jobId), job);
      }
      void queryClient.invalidateQueries({ queryKey: jobKeys.all });
      void queryClient.invalidateQueries({ queryKey: installationKeys.all });
    },
  });
}

/**
 * Answer a parked update's conflicts and resume it.
 *
 * The decisions are judged against the **frozen** plan on the job, not against a fresh
 * one — an answer arriving hours later must be validated against the diff the person
 * actually saw.
 */
export function useResolveConflicts(updateJobId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (choices: Record<string, UpdateChoice>): Promise<ImportJob> => {
      const response = await api.post<{ data?: ImportJob }>(
        `${IMPORTS_PATH}/${encodeURIComponent(updateJobId)}/conflicts`,
        { choices }
      );
      if (!response.data) throw new Error('Conflict resolution response carried no job');
      return response.data;
    },
    onSuccess: (job) => {
      recordJobVersion(updateJobId, job.version);
      queryClient.setQueryData(jobKeys.detail(updateJobId), job);
      void queryClient.invalidateQueries({ queryKey: jobKeys.all });
    },
  });
}
