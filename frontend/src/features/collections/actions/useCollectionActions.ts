/**
 * `useCollectionActions`: the actions a collection's type configures, filtered by what the
 * caller may do, plus the run function.
 *
 * Actions live on the type record (`GET collection-types/{typeId}`), not on the collection.
 * An action the caller lacks the permission for stays in the list, disabled with a reason, so
 * the control is discoverable and its tooltip says why.
 */

import { useCallback } from 'react';
import { useAbility } from '@casl/react';
import { useRouter } from '@tanstack/react-router';
import { mapHref, usePathMap } from '@/shared/components/navigation/spaceLinks';
import { AbilityContext } from '@/authorization/ability';
import type { AppAbility } from '@/authorization/types';
import { useAuthUser } from '@/features/auth';
import { useCollectionType, useRunCollectionAction } from '../api';
import type { ActionSlot, CollectionSummary, RunActionResult, TypeAction } from '../types';
import {
  ITEM_SLOTS,
  isInternalRoute,
  linkPath,
  resolveSlot,
  type ResolvedAction,
} from './actionModel';

/** What a run produced: a started execution, a started run group, or a navigation. */
export type ActionRunOutcome =
  | { kind: 'execution'; action: TypeAction; executionId: string }
  | { kind: 'runGroup'; action: TypeAction; runGroupId: string; totalSubjects: number }
  | { kind: 'navigated'; action: TypeAction };

export interface UseCollectionActionsResult {
  /** The type's actions for one slot, resolved for the caller and the selection (ref keys). */
  actionsFor: (slot: ActionSlot, selection?: readonly string[]) => ResolvedAction[];
  isLoading: boolean;
  isError: boolean;
  isRunning: boolean;
  /** Run one action. A link navigates; a pipeline action calls the run route. */
  run: (
    action: TypeAction,
    slot: ActionSlot,
    selection?: readonly string[]
  ) => Promise<ActionRunOutcome>;
}

function toOutcome(
  action: TypeAction,
  result: RunActionResult,
  selectionSize: number
): ActionRunOutcome {
  if (result.runGroupId) {
    return {
      kind: 'runGroup',
      action,
      runGroupId: result.runGroupId,
      totalSubjects: selectionSize,
    };
  }
  if (result.executionId) return { kind: 'execution', action, executionId: result.executionId };
  throw new Error('The action run returned no execution and no run group');
}

export function useCollectionActions(
  collection: CollectionSummary | null | undefined
): UseCollectionActionsResult {
  const ability = useAbility(AbilityContext) as AppAbility;
  const router = useRouter();
  const pathMap = usePathMap();
  const tenantId = useAuthUser()?.tenantId ?? '';
  const typeQuery = useCollectionType(collection?.typeId, {
    enabled: Boolean(collection),
    // Without the types right a collection has no type actions.
    expectedStatuses: [403],
  });
  const runAction = useRunCollectionAction();

  const actionsFor = useCallback(
    (slot: ActionSlot, selection: readonly string[] = []): ResolvedAction[] => {
      if (!collection || !typeQuery.data) return [];
      const slotActions = typeQuery.data.actions?.[slot] ?? [];
      return resolveSlot(
        slotActions,
        slot,
        { ...collection, tenantId },
        (action, subject) => ability.can(action as never, subject as never),
        selection
      );
    },
    [ability, collection, tenantId, typeQuery.data]
  );

  const run = useCallback(
    async (
      action: TypeAction,
      slot: ActionSlot,
      selection: readonly string[] = []
    ): Promise<ActionRunOutcome> => {
      if (!collection) throw new Error('No collection to run the action on');
      if (action.target.kind === 'link') {
        if (!isInternalRoute(action.target.route)) {
          throw new Error('A link action must target an in-app route');
        }
        const path = linkPath(action.target.route, collection.id);
        router.history.push((pathMap && mapHref(pathMap, path)) ?? path);
        return { kind: 'navigated', action };
      }
      // Only an action that acts on items sends them; a whole-collection action never does.
      const sendsItems = action.target.input === 'items' || ITEM_SLOTS.includes(slot);
      const itemRefs = sendsItems && selection.length > 0 ? [...selection] : undefined;
      const result = await runAction.mutateAsync({
        collectionId: collection.id,
        actionId: action.id,
        data: itemRefs ? { itemRefs } : undefined,
      });
      return toOutcome(action, result, selection.length);
    },
    [collection, router, pathMap, runAction]
  );

  return {
    actionsFor,
    isLoading: typeQuery.isLoading,
    isError: typeQuery.isError,
    isRunning: runAction.isPending,
    run,
  };
}
