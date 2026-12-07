/**
 * Import initiation — preview a plan, then submit it (UJ-1 steps 3–5).
 *
 * The preview is a POST with read semantics: it computes the same job-shaped
 * envelope a submitted job renders ("one renderer serves preview,
 * the running job and the rollback confirmation") and persists nothing. It is
 * modelled as a query, keyed on the supplied variables, so re-previewing with
 * values filled in shrinks the missing set live — which is the whole reason the
 * endpoint accepts variables at all.
 *
 * The submit is the moment the job becomes durable: its response IS the
 * job, so it is written straight into the job cache and the version high-water
 * mark is recorded — otherwise the first poll could be discarded as stale.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/shared/api';

import type { ImportJob } from '../types';
import type { EntryPlane } from './index';
import { jobKeys, recordJobVersion } from './jobs';

/** Values the user supplies, keyed verbatim by variable name. */
export type SuppliedVariables = Record<string, unknown>;

const PREVIEW_PATHS: Record<EntryPlane, (id: string, version: string) => string> = {
  package: (id, version) =>
    `templates/packages/${encodeURIComponent(id)}/releases/${encodeURIComponent(version)}/preview`,
  resource: (id, version) =>
    `templates/resources/${encodeURIComponent(id)}/releases/${encodeURIComponent(version)}/preview`,
};

const IMPORT_PATHS: Record<EntryPlane, (id: string, version: string) => string> = {
  package: (id, version) =>
    `templates/packages/${encodeURIComponent(id)}/releases/${encodeURIComponent(version)}/import`,
  resource: (id, version) =>
    `templates/resources/${encodeURIComponent(id)}/releases/${encodeURIComponent(version)}/import`,
};

/**
 * A stable key for the supplied values.
 *
 * Sorted so `{a,b}` and `{b,a}` are one preview — object key order is an
 * artifact of typing order, not a different question.
 */
function variablesKey(variables: SuppliedVariables): string {
  return JSON.stringify(
    Object.keys(variables)
      .sort()
      .map((name) => [name, variables[name]])
  );
}

export const previewKeys = {
  all: ['templates', 'preview'] as const,
  plan: (plane: EntryPlane, entryId: string, version: string, variables: SuppliedVariables) =>
    [...previewKeys.all, plane, entryId, version, variablesKey(variables)] as const,
};

/**
 * Dry-run the import with the values supplied so far.
 *
 * The caller debounces `variables`; every distinct value set is its own cache
 * entry, so stepping back to a previous answer re-renders instantly rather than
 * re-asking.
 */
export function useImportPreview(
  plane: EntryPlane,
  entryId: string,
  version: string | null,
  variables: SuppliedVariables
) {
  return useQuery({
    queryKey: previewKeys.plan(plane, entryId, version ?? '', variables),
    enabled: Boolean(version),
    queryFn: async (): Promise<ImportJob> => {
      // `api.post(url, body)` — the second argument IS the body. Wrapping it in
      // `{ json: ... }` sends a literal "json" key, which strict Pydantic
      // parsing refuses with "Extra inputs are not permitted" (found live).
      const response = await api.post<{ data?: ImportJob }>(
        PREVIEW_PATHS[plane](entryId, version as string),
        { variables }
      );
      if (!response.data) throw new Error('Preview response carried no data');
      return response.data;
    },
    // A preview of the same inputs is stable until the catalog changes; a minute
    // keeps back-and-forth editing cheap without letting a stale plan linger.
    staleTime: 60_000,
  });
}

/** Submit the import. The response is the durable job. */
export function useSubmitImport(plane: EntryPlane, entryId: string, version: string | null) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (variables: SuppliedVariables): Promise<ImportJob> => {
      const response = await api.post<{ data?: ImportJob }>(
        IMPORT_PATHS[plane](entryId, version as string),
        { variables }
      );
      if (!response.data?.jobId) throw new Error('Import submission returned no job');
      return response.data;
    },
    onSuccess: (job) => {
      if (!job.jobId) return;
      recordJobVersion(job.jobId, job.version);
      queryClient.setQueryData(jobKeys.detail(job.jobId), job);
      // The history list and its strip move the moment a job exists.
      void queryClient.invalidateQueries({ queryKey: jobKeys.all });
    },
  });
}
