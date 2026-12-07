/**
 * useCollectionCardActions — real actions for collection cards.
 *
 * Every action here is wired to a real mutation; none is stubbed. The set is
 * gated on what the caller may actually do, using the `permissions` block the API
 * returns per collection (`canEdit` / `canDelete` / `canShare`) rather than
 * guessing from ownership — the server already computed the answer, including
 * shares and team roles, and it is the only thing that will be enforced.
 *
 * One gate is not derived from permissions: **rules only exist for dynamic and
 * hybrid collections**, so a manual collection does not offer the action at all.
 *
 * Same shape as useAssetCardActions: { getActions, dialogs }.
 */

import { useCallback, useMemo, useState, type ReactNode } from 'react';
import { FolderTree, PencilIcon, Share2, Sparkles, StarIcon, TrashIcon } from 'lucide-react';
import {
  CollectionFormDialog,
  CollectionRulesDialog,
  DeleteCollectionDialog,
  MoveCollectionDialog,
  ShareCollectionDialog,
} from '@/features/collections/components';
import { useToggleCollectionFavorite } from '@/features/collections/api';
import type { Collection } from '@/features/collections/types';
import type { CollectionCardData, GenericCardAction } from '../types';

export type CollectionCardAction = GenericCardAction<CollectionCardData>;

export interface UseCollectionCardActionsResult {
  getActions: (data: CollectionCardData) => CollectionCardAction[];
  dialogs: ReactNode;
}

/**
 * The card data is a projection of a Collection. The dialogs need the richer
 * shape, so carry the fields they read across rather than refetching.
 */
function toCollection(data: CollectionCardData): Collection {
  return {
    ...(data as unknown as Collection),
    collectionId: data.id,
  };
}

export function useCollectionCardActions(): UseCollectionCardActionsResult {
  const toggleFavorite = useToggleCollectionFavorite();

  const [editTarget, setEditTarget] = useState<CollectionCardData | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<CollectionCardData | null>(null);
  const [shareTarget, setShareTarget] = useState<CollectionCardData | null>(null);
  const [rulesTarget, setRulesTarget] = useState<CollectionCardData | null>(null);
  const [moveTarget, setMoveTarget] = useState<CollectionCardData | null>(null);

  const getActions = useCallback(
    (data: CollectionCardData): CollectionCardAction[] => {
      const perms = data.permissions;
      // Absent permissions means the API did not say — treat as read-only rather
      // than assuming the caller may write.
      const canEdit = perms?.canEdit ?? false;
      const canDelete = perms?.canDelete ?? false;
      const canShare = perms?.canShare ?? false;
      const membership = (data as { membershipType?: string }).membershipType ?? 'manual';
      const hasRules = membership === 'dynamic' || membership === 'hybrid';

      const actions: CollectionCardAction[] = [
        {
          id: 'favorite',
          labelKey: data.isFavorite ? 'CARD_ACTIONS.UNFAVORITE' : 'CARD_ACTIONS.FAVORITE',
          icon: StarIcon,
          placement: 'inline',
          isActive: (d) => Boolean(d.isFavorite),
          onAction: (d) =>
            toggleFavorite.mutate({
              collectionId: d.id,
              isFavorite: Boolean(d.isFavorite),
            }),
        },
      ];

      if (canEdit) {
        actions.push({
          id: 'edit',
          labelKey: 'CARD_ACTIONS.EDIT',
          icon: PencilIcon,
          placement: 'overflow',
          onAction: setEditTarget,
        });
        actions.push({
          id: 'move',
          labelKey: 'CARD_ACTIONS.MOVE',
          icon: FolderTree,
          placement: 'overflow',
          onAction: setMoveTarget,
        });
      }

      if (canEdit && hasRules) {
        actions.push({
          id: 'rules',
          labelKey: 'CARD_ACTIONS.RULES',
          icon: Sparkles,
          placement: 'overflow',
          onAction: setRulesTarget,
        });
      }

      if (canShare) {
        actions.push({
          id: 'share',
          labelKey: 'CARD_ACTIONS.SHARE',
          icon: Share2,
          placement: 'overflow',
          onAction: setShareTarget,
        });
      }

      if (canDelete) {
        actions.push({
          id: 'delete',
          labelKey: 'CARD_ACTIONS.DELETE',
          icon: TrashIcon,
          placement: 'overflow',
          variant: 'danger',
          onAction: setDeleteTarget,
        });
      }

      return actions;
    },
    [toggleFavorite]
  );

  const dialogs = useMemo(
    () => (
      <>
        <CollectionFormDialog
          isOpen={editTarget !== null}
          onClose={() => setEditTarget(null)}
          collection={editTarget ? toCollection(editTarget) : null}
        />
        <DeleteCollectionDialog
          isOpen={deleteTarget !== null}
          onClose={() => setDeleteTarget(null)}
          collectionId={deleteTarget?.id ?? null}
          collectionName={deleteTarget?.name}
          subCollectionCount={deleteTarget?.subCollectionCount ?? 0}
        />
        <ShareCollectionDialog
          isOpen={shareTarget !== null}
          onClose={() => setShareTarget(null)}
          collectionId={shareTarget?.id ?? null}
          collectionName={shareTarget?.name}
        />
        <CollectionRulesDialog
          isOpen={rulesTarget !== null}
          onClose={() => setRulesTarget(null)}
          collectionId={rulesTarget?.id ?? null}
          collectionName={rulesTarget?.name}
          membershipType={
            (rulesTarget as { membershipType?: 'manual' | 'dynamic' | 'hybrid' } | null)
              ?.membershipType ?? 'manual'
          }
        />
        <MoveCollectionDialog
          isOpen={moveTarget !== null}
          onClose={() => setMoveTarget(null)}
          collection={moveTarget ? toCollection(moveTarget) : null}
        />
      </>
    ),
    [editTarget, deleteTarget, shareTarget, rulesTarget, moveTarget]
  );

  return { getActions, dialogs };
}
