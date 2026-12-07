/**
 * Node update availability — the bulk read the canvas and the pipelines list
 * both feed from.
 *
 * One call per page/graph (never a request per node): the caller passes the
 * `{nodeId, version}` references it is rendering and gets, per reference, the
 * shared {@link UpdateAvailability} answer keyed `{nodeId}@{version}`. Mirrors
 * `useTemplateUpdateAvailability` deliberately — same query shape, same
 * order-insensitive key, so the two version surfaces behave identically.
 *
 * A query, not a mutation: the answer is cacheable and re-runs when the node set
 * changes, and it must not fire on mount with an empty set. (The old
 * `useCheckNodeUpdates` mutation is left in place for any imperative caller, but
 * every rendering surface uses this.)
 */
import { useQuery } from '@tanstack/react-query';

import { api } from '@/shared/api';
import type { UpdateAvailability } from '@/shared/api/updateAvailability';

/** One node reference to ask about. */
export interface NodeUpdateRef {
  nodeId: string;
  version: string;
}

/** The wire row — the shared answer plus its lookup coordinates. */
interface NodeUpdateAvailabilityRow extends UpdateAvailability {
  nodeId: string;
  ref: string;
}

/** Lookup key for one node reference — matches the backend `{nodeId}@{version}`. */
export function nodeUpdateKeyOf(ref: NodeUpdateRef): string {
  return `${ref.nodeId}@${ref.version}`;
}

export const nodeUpdateAvailabilityKeys = {
  all: ['nodes', 'update-availability'] as const,
  page: (refs: NodeUpdateRef[]) =>
    [
      'nodes',
      'update-availability',
      // Order-insensitive: the same graph in a different node order is the same question.
      [...refs.map(nodeUpdateKeyOf)].sort().join(','),
    ] as const,
};

/**
 * Bulk node update-availability for one page/graph of references. Returns a map
 * keyed by `nodeUpdateKeyOf(ref)` so a node looks itself up directly.
 */
export function useNodeUpdateAvailability(refs: NodeUpdateRef[]) {
  return useQuery({
    queryKey: nodeUpdateAvailabilityKeys.page(refs),
    enabled: refs.length > 0,
    // Node versions change when a catalog node is published — rare — so a minute
    // of staleness spares a page hopping tabs from re-asking.
    staleTime: 60_000,
    queryFn: async (): Promise<Record<string, UpdateAvailability>> => {
      const response = await api.post<{ data?: { items?: NodeUpdateAvailabilityRow[] } }>(
        'nodes/update-availability',
        { nodes: refs.map((r) => ({ nodeId: r.nodeId, version: r.version })) }
      );
      const items = response.data?.items ?? [];
      return Object.fromEntries(items.map((item) => [item.ref, item]));
    },
  });
}
