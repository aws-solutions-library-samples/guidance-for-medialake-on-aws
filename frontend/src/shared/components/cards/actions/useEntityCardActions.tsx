/**
 * Surface-aware entity card actions.
 *
 * The hook is hosted once by EntityListCard's renderer. Descriptors are then
 * resolved per model so favorite labels and pressed state reflect that entity,
 * while browse-only deletion appears only when an authorised host supplied the
 * confirmed callback.
 */

import { useCallback } from 'react';
import { useNavigate } from '@/shared/components/navigation/spaceLinks';
import { Heart, Info, Trash2 } from 'lucide-react';
import { useAddFavorite, useRemoveFavorite } from '@/features/me/api/meHooks';
import { useFavoriteStatus } from '@/features/me/hooks/useFavoriteStatus';
import { useOptionalEntityActionsContext } from '@/features/entities/contexts';
import type { EntityCardModel } from '@/features/entities/model/entityCard';
import { useI18n } from '@/i18n';
import { toast } from '@/shared/toast';
import { logger } from '@/utils/logger';
import type { GenericCardAction } from '../types';

const FAVORITE_ITEM_TYPE = 'entity';

export type EntityCardSurface = 'browse' | 'search';

export interface UseEntityCardActionsResult {
  /** Resolve dynamic labels/state for one model. */
  getActions: (model: EntityCardModel) => GenericCardAction<EntityCardModel>[];
  isFavorited: (entityId: string) => boolean;
}

/** @param entityIds The entities the surface shows; their favorite state is looked up. */
export function useEntityCardActions(
  surface: EntityCardSurface,
  entityIds: readonly string[]
): UseEntityCardActionsResult {
  const navigate = useNavigate();
  const hostActions = useOptionalEntityActionsContext();
  const { t } = useI18n('entities');
  const { favoriteIds: favoriteSet, isKnown: isFavoriteKnown } = useFavoriteStatus(
    FAVORITE_ITEM_TYPE,
    entityIds
  );
  const addFavorite = useAddFavorite();
  const removeFavorite = useRemoveFavorite();

  const isFavorited = useCallback((entityId: string) => favoriteSet.has(entityId), [favoriteSet]);

  const toggleFavorite = useCallback(
    async (model: EntityCardModel) => {
      const favorited = favoriteSet.has(model.id);
      try {
        if (favorited) {
          await removeFavorite.mutateAsync({ itemType: FAVORITE_ITEM_TYPE, itemId: model.id });
        } else {
          await addFavorite.mutateAsync({ itemType: FAVORITE_ITEM_TYPE, itemId: model.id });
        }
      } catch (error) {
        logger.error('[EntityCard] Favorite toggle failed', {
          entityId: model.id,
          message: error instanceof Error ? error.message : String(error),
        });
        toast.error(t('CARD_ACTIONS.FAVORITE_FAILED'));
      }
    },
    [favoriteSet, addFavorite, removeFavorite, t]
  );

  const openDetails = useCallback(
    (model: EntityCardModel) => {
      void navigate({
        to: '/metadata/entities/$entityId',
        params: { entityId: model.id },
      });
    },
    [navigate]
  );

  const deleteFromBrowse = surface === 'browse' ? hostActions?.onDelete : undefined;

  const getActions = useCallback(
    (model: EntityCardModel): GenericCardAction<EntityCardModel>[] => {
      const favorited = favoriteSet.has(model.id);
      const actions: GenericCardAction<EntityCardModel>[] = [
        {
          id: 'favorite',
          labelKey: favorited
            ? 'entities:CARD_ACTIONS.UNFAVORITE'
            : 'entities:CARD_ACTIONS.FAVORITE',
          icon: Heart,
          placement: 'inline',
          isActive: () => favorited,
          // Unknown until the lookup answers: a press now could add a duplicate.
          isDisabled: () => !isFavoriteKnown(model.id),
          onAction: () => void toggleFavorite(model),
        },
        {
          id: 'details',
          labelKey: 'entities:CARD_ACTIONS.DETAILS',
          icon: Info,
          placement: 'primary',
          onAction: () => openDetails(model),
        },
      ];
      if (deleteFromBrowse) {
        actions.push({
          id: 'delete',
          labelKey: 'entities:CARD_ACTIONS.DELETE',
          icon: Trash2,
          placement: 'overflow',
          variant: 'danger',
          onAction: () => deleteFromBrowse(model.id, model.title),
        });
      }
      return actions;
    },
    [deleteFromBrowse, favoriteSet, isFavoriteKnown, openDetails, toggleFavorite]
  );

  return { getActions, isFavorited };
}
