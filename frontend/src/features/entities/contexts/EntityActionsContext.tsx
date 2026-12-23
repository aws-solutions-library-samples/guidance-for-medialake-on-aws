import { createContext, useContext, useCallback, useMemo, type ReactNode } from 'react';
import { useNavigate } from '@/shared/components/navigation/spaceLinks';
import type { Entity } from '../types';
import { logger } from '@/utils/logger';

export interface EntityActionsContextValue {
  onFavorite: (entityId: string) => void | Promise<void>;
  onAddToCollection: (entityId: string) => void;
  onViewDetails: (entityId: string) => void;
  /** `name` is what the confirmation calls the entity (the card's title). */
  onDelete: ((entityId: string, name?: string) => void | Promise<void>) | undefined;
  onEntityClick: (entity: Entity) => void;
}

const EntityActionsContext = createContext<EntityActionsContextValue | null>(null);

interface EntityActionsProviderProps {
  children: ReactNode;
  onFavoriteOverride?: (entityId: string) => void | Promise<void>;
  onDeleteOverride?: (entityId: string, name?: string) => void | Promise<void>;
  /** When false, onDelete will be undefined — hiding delete buttons in EntityCard */
  canDelete?: boolean;
}

export function EntityActionsProvider({
  children,
  onFavoriteOverride,
  onDeleteOverride,
  canDelete = true,
}: EntityActionsProviderProps) {
  const navigate = useNavigate();

  const handleFavorite = useCallback(
    async (entityId: string) => {
      if (onFavoriteOverride) {
        return onFavoriteOverride(entityId);
      }
      // Default implementation - toggle favorite in local state
      logger.debug('[EntityActionsContext] Toggle favorite for entity', { entityId });
      // TODO: Integrate with API when available
    },
    [onFavoriteOverride]
  );

  const handleAddToCollection = useCallback((entityId: string) => {
    logger.debug('[EntityActionsContext] Add to collection', { entityId });
    // TODO: Open collection selection modal
  }, []);

  const handleViewDetails = useCallback(
    (entityId: string) => {
      navigate({ to: '/metadata/entities/$entityId', params: { entityId } });
    },
    [navigate]
  );

  const handleDelete = useCallback(
    async (entityId: string, name?: string) => {
      if (onDeleteOverride) {
        return onDeleteOverride(entityId, name);
      }
      // Default implementation
      logger.debug('[EntityActionsContext] Delete entity', { entityId });
      // TODO: Show confirmation modal and call API
    },
    [onDeleteOverride]
  );

  const handleEntityClick = useCallback(
    (entity: Entity) => {
      navigate({ to: '/metadata/entities/$entityId', params: { entityId: entity.id } });
    },
    [navigate]
  );

  const value = useMemo<EntityActionsContextValue>(
    () => ({
      onFavorite: handleFavorite,
      onAddToCollection: handleAddToCollection,
      onViewDetails: handleViewDetails,
      // A delete descriptor exists only when the host supplied the real,
      // confirmed operation and the current user is authorised for it.
      onDelete: canDelete && onDeleteOverride ? handleDelete : undefined,
      onEntityClick: handleEntityClick,
    }),
    [
      handleFavorite,
      handleAddToCollection,
      handleViewDetails,
      handleDelete,
      handleEntityClick,
      canDelete,
      onDeleteOverride,
    ]
  );

  return <EntityActionsContext.Provider value={value}>{children}</EntityActionsContext.Provider>;
}

export function useOptionalEntityActionsContext(): EntityActionsContextValue | null {
  return useContext(EntityActionsContext);
}

export function useEntityActionsContext(): EntityActionsContextValue {
  const context = useOptionalEntityActionsContext();

  if (!context) {
    throw new Error('useEntityActionsContext must be used within an EntityActionsProvider.');
  }

  return context;
}
