/** One item's assignments: the panel's list and a retire's count. */
import { useQuery } from '@tanstack/react-query';
import { listItemAssignments } from '../api/agentsApi';

export type AssignableItemType = 'server' | 'skill';

export const assignmentsKey = (itemType: AssignableItemType, itemId: string) =>
  ['agents', 'assignments', itemType, itemId] as const;

/** One item's assignments (GET /agents/assignments?itemType=&itemId=). */
export function useItemAssignments(itemType: AssignableItemType, itemId: string, enabled = true) {
  return useQuery({
    queryKey: assignmentsKey(itemType, itemId),
    queryFn: () => listItemAssignments(itemType, itemId),
    enabled,
  });
}
