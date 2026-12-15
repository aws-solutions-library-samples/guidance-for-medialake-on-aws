/**
 * SharedCollectionsWidget Component
 *
 * Displays collections shared with the current user, from the collections API.
 */

import { useMemo } from 'react';
import { UsersRound } from 'lucide-react';
import { useNavigate } from '@tanstack/react-router';
import { useQueryErrorResetBoundary } from '@tanstack/react-query';
import { useCollections } from '@/features/collections/api';
import { toCollectionCardData } from '@/features/collections/mappers';
import { COLLECTION_DETAIL_ROUTE } from '@/features/collections/paths';
import { useAuthUser } from '@/features/auth';
import { EmptyState } from '../EmptyState';
import { WidgetContentGrid } from '../WidgetContentGrid';
import { CompactCollectionCard, CardConfigProvider } from '@/shared/components/cards';
import type { BaseWidgetProps } from '../../types';
import type { CollectionCardData } from '@/shared/components/cards';
import { useI18n } from '@/i18n';
import { Button, Skeleton } from '@/shared/components/ui/primitives';

const DEFAULT_MAX_ITEMS = 20;

export function SharedCollectionsWidget({ widgetId }: BaseWidgetProps) {
  // widgetId available for widget-specific operations
  void widgetId;
  const { t } = useI18n(['dashboard', 'common']);
  const navigate = useNavigate();
  const { reset } = useQueryErrorResetBoundary();
  const userId = useAuthUser()?.id;
  const { data, isLoading, isError, refetch } = useCollections(
    { sort: '-updatedAt', limit: DEFAULT_MAX_ITEMS * 2 },
    { staleTime: 5 * 60 * 1000 } // 5 minutes
  );

  const collections = useMemo(
    () =>
      (data ?? [])
        // Shared with me: readable collections somebody else owns.
        .filter((c) => c.owner.id !== userId)
        .slice(0, DEFAULT_MAX_ITEMS)
        .map((c) => toCollectionCardData(c)),
    [data, userId]
  );

  const handleCollectionClick = (collection: CollectionCardData) => {
    void navigate({ to: COLLECTION_DETAIL_ROUTE, params: { collectionId: collection.id } });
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
        icon={<UsersRound className="w-12 h-12" />}
        title={t('WIDGETS.SHARED_COLLECTIONS.EMPTY_TITLE')}
        description={t('WIDGETS.SHARED_COLLECTIONS.EMPTY_DESC')}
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
