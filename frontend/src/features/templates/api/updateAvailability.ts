/**
 * Version currency — the single bulk read every currency surface feeds from.
 *
 * Bounded bulk reads for the rendered page set: callers pass the runtime references it is
 * rendering and gets, per reference, whether the source template has a newer
 * version this tenant may see. Nothing here is cached beyond the query — no
 * consumer stores an update-available flag of its own (AR30), because keeping
 * it true would mean re-implementing targeting and availability client-side.
 */
import { useQuery } from '@tanstack/react-query';

import { api } from '@/shared/api';

export type UpdateAvailabilityStatus =
  | 'current'
  | 'update_available'
  | 'no_lineage'
  | 'source_unavailable';

export interface UpdateAvailabilityRef {
  destination: string;
  runtimeResourceId: string;
}

export interface UpdateAvailabilityItem {
  destination: string;
  runtimeResourceId: string;
  status: UpdateAvailabilityStatus;
  /**
   * Cross-resource alias of {@link status} — the same value under the field name
   * every other domain (nodes, prompts, schemas, agents) answers with.
   *
   * Templates predates the standardisation, so its wire keeps the legacy names and
   * adds the shared ones alongside. Prefer these in new code so one renderer can
   * consume every domain; the legacy names stay because the entities gateway
   * restates them deliberately and existing clients read them.
   */
  state?: UpdateAvailabilityStatus;
  /** Shared alias of {@link importedVersion}. */
  currentVersion?: string;
  /** Shared alias of {@link newestVisibleVersion} — only with `update_available`. */
  latestVersion?: string;
  /** Shared remedy discriminator — `template_update`, carrying the source job. */
  remedy?: { kind: 'template_update'; sourceJobId?: string };
  /** The tenant's own provenance — absent for `no_lineage`/`source_unavailable`. */
  importedVersion?: string;
  /** Present only when `status === 'update_available'`. */
  newestVisibleVersion?: string;
  /**
   * The import that created this resource, present only with `update_available`.
   *
   * The route to the *remedy*. The update planner hangs off the job (it holds the
   * variables the base reconstruction needs), so this is what turns the chip from a
   * notification into an action — the catalog link it used to carry leads only to a fresh
   * import, which makes a second copy and leaves this resource stale forever (AR31).
   */
  sourceJobId?: string;
  /** The source entry, for the click-through. Absent for `no_lineage`. */
  entry?: { plane: 'internal_template' | 'package' | 'resource'; entryId: string };
}

/** Backend request limit; larger infinite lists are split into bounded reads. */
const UPDATE_AVAILABILITY_BATCH_SIZE = 100;

/** Lookup key for one reference — the shape consumers index the map by. */
export function updateAvailabilityKeyOf(ref: UpdateAvailabilityRef): string {
  return `${ref.destination}:${ref.runtimeResourceId}`;
}

export const updateAvailabilityKeys = {
  all: ['templates', 'currency'] as const,
  page: (refs: UpdateAvailabilityRef[]) =>
    [
      'templates',
      'currency',
      // Order-insensitive: the same page in a different sort is the same question.
      [...refs.map(updateAvailabilityKeyOf)].sort().join(','),
    ] as const,
};

/**
 * Bulk currency for one page of references. Returns a map keyed by
 * `updateAvailabilityKeyOf(ref)` so a row looks itself up without positional bookkeeping.
 */
export function useTemplateUpdateAvailability(refs: UpdateAvailabilityRef[]) {
  return useQuery({
    queryKey: updateAvailabilityKeys.page(refs),
    enabled: refs.length > 0,
    // Revalidate every mount even inside the minute cache window. A completed
    // upgrade can otherwise leave a historically true update flag in cache and
    // flash it before a later background read removes it.
    refetchOnMount: 'always',
    staleTime: 60_000,
    queryFn: async (): Promise<Record<string, UpdateAvailabilityItem>> => {
      const batches = Array.from(
        { length: Math.ceil(refs.length / UPDATE_AVAILABILITY_BATCH_SIZE) },
        (_, index) =>
          refs.slice(
            index * UPDATE_AVAILABILITY_BATCH_SIZE,
            (index + 1) * UPDATE_AVAILABILITY_BATCH_SIZE
          )
      );
      const responses = await Promise.all(
        batches.map((batch) =>
          api.post<{ data?: { items?: UpdateAvailabilityItem[] } }>(
            'templates/update-availability',
            { refs: batch }
          )
        )
      );
      const items = responses.flatMap((response) => response.data?.items ?? []);
      return Object.fromEntries(items.map((item) => [updateAvailabilityKeyOf(item), item]));
    },
  });
}
