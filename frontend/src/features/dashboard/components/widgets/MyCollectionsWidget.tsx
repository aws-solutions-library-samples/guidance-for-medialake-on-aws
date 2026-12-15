/**
 * MyCollectionsWidget Component
 *
 * Displays the user's own (non-shared) collections from the collections API.
 */

import { useMemo } from 'react';
import { Folder } from 'lucide-react';
import { useNavigate } from '@tanstack/react-router';
import { useQueryErrorResetBoundary } from '@tanstack/react-query';
import { useCollections } from '@/features/collections/api';
import { toCollectionCardData } from '@/features/collections/mappers';
import { COLLECTIONS_LIST_PATH, COLLECTION_DETAIL_ROUTE } from '@/features/collections/paths';
import { useAuthUser } from '@/features/auth';
import { EmptyState } from '../EmptyState';
import { WidgetContentGrid } from '../WidgetContentGrid';
import { CompactCollectionCard, CardConfigProvider } from '@/shared/components/cards';
import type { BaseWidgetProps } from '../../types';
import type { CollectionCardData } from '@/shared/components/cards';
import { useI18n } from '@/i18n';
import { useCollectionPermissions } from '@/authorization';
import { Button, Skeleton } from '@/shared/components/ui/primitives';

const DEFAULT_MAX_ITEMS = 20;

export function MyCollectionsWidget({ widgetId }: BaseWidgetProps) {
  // widgetId is available for future use (e.g., widget-specific settings)
  void widgetId;
  const { t } = useI18n(['dashboard', 'common']);
  const { canCreate } = useCollectionPermissions();
  const navigate = useNavigate();
  const { reset } = useQueryErrorResetBoundary();
  const userId = useAuthUser()?.id;
  const { data, isLoading, isError, refetch } = useCollections(
    { ownerId: userId, sort: '-updatedAt', limit: DEFAULT_MAX_ITEMS },
    { staleTime: 5 * 60 * 1000, enabled: Boolean(userId) } // 5 minutes
  );

  const collections = useMemo(
    () => (data ?? []).slice(0, DEFAULT_MAX_ITEMS).map((c) => toCollectionCardData(c)),
    [data]
  );

  const handleCollectionClick = (collection: CollectionCardData) => {
    void navigate({ to: COLLECTION_DETAIL_ROUTE, params: { collectionId: collection.id } });
  };

  const handleCreateCollection = () => {
    void navigate({ to: COLLECTIONS_LIST_PATH });
  };

  if (isLoading) {
    return (
      <div className="h-full p-4 grid grid-cols-2 sm:grid-cols-3 gap-3">
        {Array.from({ length: 3 }).map((_, i) => (
          <Skeleton key={i} variant="rectangular" height="120px" />
        ))}
      </div>
    );
  }

  if (isError) {
    return (
      <div className="h-full flex flex-col items-center justify-center gap-3 p-4">
        <p className="text-sm text-text-secondary">{t('common:ERRORS.LOAD_FAILED')}</p>
        <Button
          variant="outline"
          size="sm"
          onPress={() => {
            reset();
            void refetch();
          }}
        >
          {t('common:ACTIONS.RETRY')}
        </Button>
      </div>
    );
  }

  if (collections.length === 0) {
    return (
      <EmptyState
        icon={<Folder className="w-12 h-12" />}
        title={t('WIDGETS.MY_COLLECTIONS.EMPTY_TITLE')}
        description={t('WIDGETS.MY_COLLECTIONS.EMPTY_DESC')}
        action={
          canCreate
            ? {
                label: t('WIDGETS.MY_COLLECTIONS.CREATE'),
                onClick: handleCreateCollection,
              }
            : undefined
        }
      />
    );
  }

  return (
    <CardConfigProvider
      screenContext="dashboard-widget"
      sizeMode="fixed"
      fixedConfig={{ size: 'small', interactionMode: 'minimal' }}
    >
      <WidgetContentGrid cardHeight={120} gap={12}>
        {collections.map((collection) => (
          <CompactCollectionCard
            key={collection.id}
            data={collection}
            onPress={() => handleCollectionClick(collection)}
          />
        ))}
      </WidgetContentGrid>
    </CardConfigProvider>
  );
}
