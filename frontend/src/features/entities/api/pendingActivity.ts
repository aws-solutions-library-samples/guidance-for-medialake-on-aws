/**
 * The caller's own write, shown in Activity at once.
 *
 * The Activity feed is a projection, so a row the caller just wrote is not in it for a
 * moment. A write made from this page records here: the authoritative row when the
 * response carries one, otherwise a synthesized row marked `pending` (the panel shows a
 * subtle "syncing" marker). The panel merges these over the indexed pages and drops each
 * as the projection delivers it (see `mergePendingRows`).
 */

import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import type { ActivityItem, ActivityRelated } from './lifecycle';

export const pendingActivityKey = (entityId: string) =>
  ['entities', 'pending-activity', entityId] as const;

export interface PendingWrite {
  kind: string;
  actorId: string | undefined;
  namespace?: string;
  changedFields?: string[];
  related?: ActivityRelated[];
  coreVersion?: number;
  fromVersion?: number;
  toVersion?: number;
  /** The row the write response carried, when it did; recorded as-is, not as pending. */
  authoritative?: ActivityItem | null;
}

let sequence = 0;

/** Insert the caller's write into the entity's pending rows. No actor, no row. */
export function recordPendingActivity(
  queryClient: QueryClient,
  entityId: string,
  write: PendingWrite,
  now: Date = new Date()
): ActivityItem | null {
  let row: ActivityItem | null = null;
  if (write.authoritative?.activityId) {
    row = { ...write.authoritative, pending: false };
  } else if (write.actorId) {
    sequence += 1;
    const id = `pending:${now.getTime()}:${sequence}`;
    row = {
      activityId: id,
      operationId: id,
      entityId,
      kind: write.kind,
      role: 'primary',
      occurredAt: now.toISOString(),
      actor: { type: 'user', id: write.actorId },
      namespace: write.namespace,
      changedFields: write.changedFields,
      related: write.related,
      coreVersion: write.coreVersion,
      fromVersion: write.fromVersion,
      toVersion: write.toVersion,
      pending: true,
    };
  }
  if (!row) return null;
  const next = row;
  queryClient.setQueryData<ActivityItem[]>(pendingActivityKey(entityId), (previous = []) =>
    [next, ...previous.filter((r) => r.activityId !== next.activityId)].slice(0, 50)
  );
  return next;
}

/** The pending rows for one entity. Never fetches: the cache is written by the mutations. */
export function usePendingActivity(entityId: string): ActivityItem[] {
  const queryClient = useQueryClient();
  const query = useQuery<ActivityItem[]>({
    queryKey: pendingActivityKey(entityId),
    queryFn: () => queryClient.getQueryData<ActivityItem[]>(pendingActivityKey(entityId)) ?? [],
    enabled: false,
    initialData: [],
    staleTime: Number.POSITIVE_INFINITY,
  });
  return query.data ?? [];
}

/** The authoritative Activity row a write response carries (`activity`), when it has one. */
export function activityFromResponse(raw: unknown): ActivityItem | null {
  const row = (raw as { activity?: ActivityItem } | null | undefined)?.activity;
  return row && typeof row.activityId === 'string' ? row : null;
}
