/**
 * useCollectionCardActions — real actions for collection cards.
 *
 * Every action here is wired to a real mutation; none is stubbed. The set is
 * gated on what the caller may actually do, using the caller's `myPermission` as the
 * `CollectionSummary` mapper derived it (`canEdit` / `canDelete` / `canShare`) rather than
 * guessing from ownership. The server computed the level, including shares, inheritance and
 * team roles, and it is the only thing that will be enforced.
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
import { useSetCollectionFavorite } from '@/features/collections/api';
import type { CollectionCardData, GenericCardAction } from '../types';

export type CollectionCardAction = GenericCardAction<CollectionCardData>;

export interface UseCollectionCardActionsResult {
  getActions: (data: CollectionCardData) => CollectionCardAction[];
  dialogs: ReactNode;
}

export function useCollectionCardActions(): UseCollectionCardActionsResult {
  const setFavorite = useSetCollectionFavorite();

  const [editTarget, setEditTarget] = useState<CollectionCardData | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<CollectionCardData | null>(null);
  const [shareTarget, setShareTarget] = useState<CollectionCardData | null>(null);
  const [rulesTarget, setRulesTarget] = useState<CollectionCardData | null>(null);
  const [moveTarget, setMoveTarget] = useState<CollectionCardData | null>(null);

  const getActions = useCallback(
    (data: CollectionCardData): CollectionCardAction[] => {
      const { canEdit, canDelete, canShare } = data;

      const actions: CollectionCardAction[] = [
        {
          id: 'favorite',
          labelKey: data.isFavorite ? 'CARD_ACTIONS.UNFAVORITE' : 'CARD_ACTIONS.FAVORITE',
          icon: StarIcon,
          placement: 'inline',
          isActive: (d) => Boolean(d.isFavorite),
          onAction: (d) =>
            setFavorite.mutate({
              collectionId: d.id,
              favorite: !d.isFavorite,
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

      if (canEdit) {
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
    [setFavorite]
  );

  const dialogs = useMemo(
    () => (
      <>
        <CollectionFormDialog
          isOpen={editTarget !== null}
          onClose={() => setEditTarget(null)}
          collection={editTarget}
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
        />
        <MoveCollectionDialog
          isOpen={moveTarget !== null}
          onClose={() => setMoveTarget(null)}
          collection={moveTarget}
        />
      </>
    ),
    [editTarget, deleteTarget, shareTarget, rulesTarget, moveTarget]
  );

  return { getActions, dialogs };
}
