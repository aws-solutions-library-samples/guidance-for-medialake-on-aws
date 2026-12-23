/**
 * CollectionTree: the collections hierarchy with its actions.
 *
 * `NavigationTree` draws the lazy, virtualized, keyboard-accessible tree and owns its store.
 * This component adds what the collections feature decides:
 *
 * - **Drag to move asks first.** A legal drop does not move anything. It opens
 *   `MoveAccessDialog`, which reads `move-preview` and lists who gains and loses access, and
 *   only Move there runs `POST collections/{id}/move`.
 * - **Context menu actions** (rename, new sub-collection, move, delete, recover) from the row
 *   menu, right click or the context-menu key.
 * - **Delete is root-only.** The dialog says so: descendants are deleted with the root, and
 *   come back when it is recovered.
 * - **Stays current.** A refetch query keyed under the children keys re-reads the opened
 *   levels whenever the list views are invalidated (a tenant refresh hint, a mutation).
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { NavigationTree } from '@/features/navigation-tree/NavigationTree';
import { useTreeStore } from '@/features/navigation-tree/tree-store';
import type { MovePlan } from '@/features/navigation-tree/tree-dnd-policy';
import { useRefreshTree } from '@/features/navigation-tree/tree-selectors';
import { useTreeCommands } from '@/features/navigation-tree/tree-commands';
import { validateMove } from '@/features/navigation-tree/tree-dnd-policy';
import { toast } from '@/shared/toast';
import { collectionKeys } from '../api';
import { DeleteCollectionDialog } from '../components/DeleteCollectionDialog';
import { MoveCollectionDialog } from '../components/MoveCollectionDialog';
import { MoveAccessDialog } from './MoveAccessDialog';

export interface CollectionTreeProps {
  selectedId?: string | null;
  onSelect?: (collectionId: string) => void;
  fillHeight?: boolean;
  height?: number;
  className?: string;
}

/** The refetch key sits under `allChildren`, so list-view invalidation reaches it. */
const TREE_REFRESH_KEY = [...collectionKeys.allChildren(), '__tree__'] as const;

/** Keeps the store current: refetches the opened levels when the query is invalidated. */
function useTreeLive(enabled: boolean) {
  const refresh = useRefreshTree();
  useQuery({
    queryKey: TREE_REFRESH_KEY,
    queryFn: async () => {
      await refresh();
      return Date.now();
    },
    enabled,
    // The first load is the tree's own, so there is nothing to fetch on mount; only an
    // invalidation of the children keys refetches.
    initialData: 0,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    refetchOnMount: false,
  });
}

interface PendingMove {
  plan: MovePlan;
  id: string;
  name: string;
  destinationName: string | null;
}

export function CollectionTree({
  selectedId = null,
  onSelect,
  fillHeight,
  height,
  className,
}: CollectionTreeProps) {
  const { executeMove, recover } = useTreeCommands();
  const rootsLoaded = useTreeStore((s) => s.rootsLoaded);
  const showDeleted = useTreeStore((s) => s.showDeleted);
  const refreshTree = useRefreshTree();
  const [pendingMove, setPendingMove] = useState<PendingMove | null>(null);
  const [isMoving, setIsMoving] = useState(false);
  const [deleteId, setDeleteId] = useState<string | null>(null);
  const [moveMenuId, setMoveMenuId] = useState<string | null>(null);

  useTreeLive(rootsLoaded);

  // Deleted collections are only in a level that was fetched asking for them, so a change
  // of "Show deleted" re-reads what is open. The first load already ran under the setting
  // it found, which is why this starts from the current value and waits for a change.
  const shownDeleted = useRef(showDeleted);
  useEffect(() => {
    if (!rootsLoaded || shownDeleted.current === showDeleted) return;
    shownDeleted.current = showDeleted;
    void refreshTree();
  }, [showDeleted, rootsLoaded, refreshTree]);

  const requestMove = useCallback(
    (plan: MovePlan) => {
      const state = useTreeStore.getState();
      const verdict = validateMove(plan, state);
      if (!verdict.ok) {
        if (verdict.reasonKey !== 'NO_OP') toast.error(verdict.reason);
        return;
      }
      const source = state.entities[plan.sourceIds[0]];
      if (!source) return;
      // A move that changes nothing about the parent (a reorder) has no access change.
      if (plan.sourceIds.length !== 1) {
        void executeMove(plan);
        return;
      }
      const destination = plan.destinationParentId
        ? (state.entities[plan.destinationParentId]?.name ?? null)
        : null;
      setPendingMove({
        plan,
        id: source.id,
        name: source.name,
        destinationName: destination,
      });
    },
    [executeMove]
  );

  const confirmMove = async () => {
    if (!pendingMove) return;
    setIsMoving(true);
    try {
      await executeMove(pendingMove.plan);
    } finally {
      setIsMoving(false);
      setPendingMove(null);
    }
  };

  const entity = (id: string | null) => (id ? useTreeStore.getState().entities[id] : undefined);
  const deleteTarget = entity(deleteId);
  const moveTarget = entity(moveMenuId);

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* "Show deleted" lives in the page's Filters panel; the tree only reads the flag. */}
      <div className="min-h-0 flex-1">
        <NavigationTree
          selectedId={selectedId}
          onSelect={onSelect}
          fillHeight={fillHeight}
          height={height}
          className={className}
          handlers={{
            onMoveRequest: requestMove,
            onMoveMenu: setMoveMenuId,
            onDelete: setDeleteId,
            onRecover: (id) => void recover(id),
          }}
        />
      </div>

      <MoveAccessDialog
        isOpen={pendingMove !== null}
        collectionId={pendingMove?.id ?? null}
        collectionName={pendingMove?.name ?? ''}
        parentId={pendingMove?.plan.destinationParentId ?? null}
        destinationName={pendingMove?.destinationName ?? null}
        isPending={isMoving}
        onCancel={() => setPendingMove(null)}
        onConfirm={() => void confirmMove()}
      />

      <DeleteCollectionDialog
        isOpen={deleteId !== null}
        onClose={() => setDeleteId(null)}
        collectionId={deleteId}
        collectionName={deleteTarget?.name}
        subCollectionCount={deleteTarget?.descendantCount ?? 0}
        explainRootOnly
        onDeleted={() => {
          if (deleteId) useTreeStore.getState().upsert({ id: deleteId, status: 'deleted' });
        }}
      />

      <MoveCollectionDialog
        isOpen={moveMenuId !== null}
        onClose={() => setMoveMenuId(null)}
        collection={moveTarget ?? null}
      />
    </div>
  );
}
