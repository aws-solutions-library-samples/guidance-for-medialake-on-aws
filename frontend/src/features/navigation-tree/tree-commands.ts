/**
 * Tree commands — the domain mutations a tree interaction performs.
 *
 * The renderer never mutates the hierarchy. It reports an intent; a command
 * validates it, applies an optimistic change, calls the API, and reconciles or
 * rolls back. Keeping that here means the behaviour is testable without a DOM and
 * identical however the intent arrives — drag, context menu, or keyboard.
 */

import { useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import {
  useCollections,
  useCreateCollection,
  useMoveCollection,
  useRecoverCollection,
  useUpdateCollection,
  collectionKeys,
} from '@/features/collections/api';
import { toCollectionSummary } from '@/features/collections/mappers';
import type { Collection } from '@/features/collections/types';
import { toast } from '@/shared/toast';
import { useI18n } from '@/i18n';
import { planFromDrop, validateMove, type MovePlan } from './tree-dnd-policy';
import { useTreeStore, type NodeId, type TreeNodeEntity } from './tree-store';

/** Map an API collection onto a tree entity. */
export function toEntity(c: Collection): TreeNodeEntity {
  const summary = toCollectionSummary(c);
  return {
    id: summary.id,
    name: summary.name,
    kind: 'collection',
    parentId: summary.parentId,
    childIds: [],
    // A count of 0 is authoritative: there is nothing to expand into.
    hasMoreChildren: summary.subCollectionCount > 0,
    childrenLoaded: summary.subCollectionCount === 0,
    childCursor: null,
    childrenLoading: false,
    permissions: {
      canRead: true,
      canRename: summary.canEdit,
      canMove: summary.canEdit,
      // A child is created by a contributor on the parent.
      canCreateChildren: summary.canContribute,
    },
    version: summary.version,
    assetCount: summary.itemCount,
    subCollectionCount: summary.subCollectionCount,
    subtreeItemCount: summary.subtreeItemCount,
    countsAsOf: c.counts.asOf,
    isShared: summary.isShared,
    // `deleted` marks the collection that was itself deleted: the one Recover applies to.
    // The API also reads everything under it as deleted; the tree shows those as deleted
    // through their ancestor, so marking them here would offer a Recover that is refused.
    status: summary.deletedHere ? 'deleted' : 'active',
    // A tenant-owned collection has no person or team to answer for it.
    isOrphaned: summary.owner.kind === 'tenant',
    canDelete: summary.canDelete,
    descendantCount: c.counts.subtreeCollectionCount,
  };
}

export function useTreeCommands() {
  const { t } = useI18n(['collections', 'common']);
  const queryClient = useQueryClient();
  const moveCollection = useMoveCollection();
  const updateCollection = useUpdateCollection();
  const createCollection = useCreateCollection();
  const recoverCollection = useRecoverCollection();

  const applyMove = useTreeStore((s) => s.applyMove);
  const setPending = useTreeStore((s) => s.setPending);
  const upsert = useTreeStore((s) => s.upsert);

  /** Validate a prospective drop without performing it (drives drop affordances). */
  const canDrop = useCallback(
    (args: { dragIds: NodeId[]; parentId: NodeId | null; index: number }) => {
      const state = useTreeStore.getState();
      return validateMove(planFromDrop(state, args), state).ok;
    },
    []
  );

  const executeMove = useCallback(
    async (plan: MovePlan) => {
      const state = useTreeStore.getState();
      const verdict = validateMove(plan, state);
      if (!verdict.ok) {
        // Only worth saying out loud for a genuine refusal; a no-op is silent.
        if (verdict.reasonKey !== 'NO_OP') toast.error(verdict.reason);
        return;
      }

      // One node at a time keeps rollback exact; multi-select moves are applied
      // sequentially so a mid-batch failure leaves the rest correct.
      for (const id of plan.sourceIds) {
        const undo = applyMove(id, plan.destinationParentId, plan.insertIndex);
        setPending(id, true);
        try {
          const moved = await moveCollection.mutateAsync({
            id,
            data: {
              parentId: plan.destinationParentId,
              expectedVersion: state.entities[id]?.version ?? 1,
            },
          });
          upsert({ id, version: moved.version });
        } catch {
          undo();
          toast.error(t('MOVE.ERROR'));
        } finally {
          setPending(id, false);
        }
      }
      // The server owns ancestor paths and counts; re-read rather than guess.
      queryClient.invalidateQueries({ queryKey: collectionKeys.all });
    },
    [applyMove, setPending, upsert, moveCollection, queryClient, t]
  );

  const rename = useCallback(
    async (id: NodeId, name: string) => {
      const trimmed = name.trim();
      const node = useTreeStore.getState().entities[id];
      if (!trimmed || !node || trimmed === node.name) return;

      const previous = node.name;
      upsert({ id, name: trimmed });
      try {
        const updated = await updateCollection.mutateAsync({
          id,
          data: { name: trimmed, expectedVersion: node.version },
        });
        upsert({ id, version: updated.version });
      } catch {
        upsert({ id, name: previous });
        toast.error(t('EDIT.ERROR'));
      }
    },
    [upsert, updateCollection, t]
  );

  const createChild = useCallback(
    async (parentId: NodeId | null, name: string) => {
      const trimmed = name.trim();
      if (!trimmed) {
        useTreeStore.getState().cancelCreate();
        return;
      }
      try {
        const created = await createCollection.mutateAsync({
          name: trimmed,
          parentId: parentId ?? undefined,
        });
        // The create reply is the whole row: show it now, without a refetch.
        useTreeStore.getState().insertChild(toEntity(created));
        toast.success(t('CREATE.SUCCESS'));
      } catch {
        toast.error(t('CREATE.ERROR'));
      }
    },
    [createCollection, t]
  );

  /**
   * Delete a collection. Only this row is flagged; its descendants are deleted with it
   * because a collection is deleted when it or any ancestor is. The row stays in the store
   * (hidden unless "show deleted" is on) so it can be recovered.
   */
  const removeNode = useCallback(
    async (id: NodeId) => {
      const node = useTreeStore.getState().entities[id];
      if (!node) return;
      upsert({ id, status: 'deleted' });
      useTreeStore.getState().setSelected([]);
    },
    [upsert]
  );

  const recover = useCallback(
    async (id: NodeId) => {
      try {
        const recovered = await recoverCollection.mutateAsync(id);
        upsert({ id, status: recovered.status, version: recovered.version });
        toast.success(t('TREE_TOOLS.RECOVER_SUCCESS'));
      } catch {
        toast.error(t('TREE_TOOLS.RECOVER_ERROR'));
      }
    },
    [recoverCollection, upsert, t]
  );

  return { canDrop, executeMove, rename, createChild, removeNode, recover };
}

/** Re-export so callers need not import the collections API directly. */
export { useCollections };
