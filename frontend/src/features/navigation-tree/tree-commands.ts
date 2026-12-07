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
  useDeleteCollectionWithCascade,
  useMoveCollection,
  useUpdateCollection,
  keys as collectionKeys,
} from '@/features/collections/api';
import type { Collection } from '@/features/collections/types';
import { toast } from '@/shared/toast';
import { useI18n } from '@/i18n';
import { planFromDrop, validateMove, type MovePlan } from './tree-dnd-policy';
import { useTreeStore, type NodeId, type TreeNodeEntity } from './tree-store';

/** Map an API collection onto a tree entity. */
export function toEntity(c: Collection): TreeNodeEntity {
  const perms = c.permissions;
  return {
    id: c.collectionId,
    name: c.name,
    kind: 'collection',
    parentId: c.parentCollectionId ?? null,
    childIds: [],
    // A count of 0 is authoritative: there is nothing to expand into.
    hasMoreChildren: (c.subCollectionCount ?? 0) > 0,
    childrenLoaded: (c.subCollectionCount ?? 0) === 0,
    childCursor: null,
    childrenLoading: false,
    permissions: {
      canRead: true,
      canRename: perms?.canEdit ?? false,
      canMove: perms?.canEdit ?? false,
      canCreateChildren: perms?.canEdit ?? false,
    },
    version: 0,
    assetCount: c.assetCount ?? 0,
    color: c.color,
    isShared: c.isShared ?? false,
    isSmart: c.membershipType === 'dynamic' || c.membershipType === 'hybrid',
  };
}

export function useTreeCommands() {
  const { t } = useI18n(['collections', 'common']);
  const queryClient = useQueryClient();
  const moveCollection = useMoveCollection();
  const updateCollection = useUpdateCollection();
  const createCollection = useCreateCollection();
  const deleteCollection = useDeleteCollectionWithCascade();

  const applyMove = useTreeStore((s) => s.applyMove);
  const setPending = useTreeStore((s) => s.setPending);
  const upsert = useTreeStore((s) => s.upsert);
  const remove = useTreeStore((s) => s.remove);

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
          await moveCollection.mutateAsync({
            collectionId: id,
            parentCollectionId: plan.destinationParentId,
          });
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
    [applyMove, setPending, moveCollection, queryClient, t]
  );

  const rename = useCallback(
    async (id: NodeId, name: string) => {
      const trimmed = name.trim();
      const node = useTreeStore.getState().entities[id];
      if (!trimmed || !node || trimmed === node.name) return;

      const previous = node.name;
      upsert({ id, name: trimmed });
      try {
        await updateCollection.mutateAsync({ id, data: { name: trimmed } });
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
      if (!trimmed) return;
      try {
        await createCollection.mutateAsync({
          name: trimmed,
          parentCollectionId: parentId ?? undefined,
        });
        toast.success(t('CREATE.SUCCESS'));
        queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      } catch {
        toast.error(t('CREATE.ERROR'));
      }
    },
    [createCollection, queryClient, t]
  );

  const removeNode = useCallback(
    async (id: NodeId) => {
      const node = useTreeStore.getState().entities[id];
      if (!node) return;
      // Cascade only when it actually has children; the API refuses otherwise and
      // asking for cascade unconditionally would over-grant the destruction.
      const cascade = node.childIds.length > 0 || node.hasMoreChildren;
      try {
        await deleteCollection.mutateAsync({ collectionId: id, cascade });
        remove(id);
        toast.success(t('DELETE.SUCCESS'));
      } catch {
        toast.error(t('DELETE.ERROR'));
      }
    },
    [deleteCollection, remove, t]
  );

  return { canDrop, executeMove, rename, createChild, removeNode };
}

/** Re-export so callers need not import the collections API directly. */
export { useCollections };
