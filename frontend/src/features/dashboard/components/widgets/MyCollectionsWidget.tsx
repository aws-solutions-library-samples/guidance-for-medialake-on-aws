/**
 * MyCollectionsWidget Component
 *
 * Displays the user's own (non-shared) collections from the collections API.
 */

import { useMemo } from 'react';
import { Folder } from 'lucide-react';
import { useQueryErrorResetBoundary } from '@tanstack/react-query';
import { useCollections } from '@/features/collections/api';
import { useCollectionCovers } from '@/features/collections/hooks/useCollectionCovers';
import type { CollectionWithCover } from '@/features/collections/hooks/useCollectionCovers';
import { EmptyState } from '../EmptyState';
import { WidgetContentGrid } from '../WidgetContentGrid';
import { CompactCollectionCard, CardConfigProvider } from '@/shared/components/cards';
import type { BaseWidgetProps } from '../../types';
import type { CollectionCardData } from '@/shared/components/cards';
import { logger } from '@/utils/logger';
import { useI18n } from '@/i18n';
import { useCollectionPermissions } from '@/authorization';
import { Button, Skeleton } from '@/shared/components/ui/primitives';

const DEFAULT_MAX_ITEMS = 20;

/** Project a Collection entity onto the card data shape. */
const toCardData = (c: CollectionWithCover): CollectionCardData => ({
  id: c.collectionId,
  name: c.name,
  // The unsigned /media/display path the API returns — see useCollectionCovers.
  coverImage: c.coverImage,
  assetCount: c.assetCount,
  totalAssetCount: c.totalAssetCount,
  subCollectionCount: c.subCollectionCount,
  isShared: c.isShared,
  isFavorite: c.isFavorite,
  owner: c.owner ?? { id: '', name: '' },
  createdAt: c.createdAt ?? '',
  updatedAt: c.updatedAt ?? '',
  // Both drive card affordances: the accent tints a coverless band (the only thing
  // that makes a wall of folders scannable), and a rule-populated collection is
  // marked because it cannot be curated by hand. Omitting them here silently
  // disabled both on the dashboard while they worked on the collections page.
  color: c.color,
  membershipType: c.membershipType,
});

export function MyCollectionsWidget({ widgetId }: BaseWidgetProps) {
  // widgetId is available for future use (e.g., widget-specific settings)
  void widgetId;
  const { t } = useI18n(['dashboard', 'common']);
  const { canCreate } = useCollectionPermissions();
  const { reset } = useQueryErrorResetBoundary();
  const { data, isLoading, isError, refetch } = useCollections(
    { isShared: false },
    { staleTime: 5 * 60 * 1000 } // 5 minutes
  );

  // Cover art is stored as an asset reference; resolve it to a presigned URL
  // client-side so the card can render it (see useCollectionCovers for why this
  // is not done server-side).
  const visible = useMemo(() => (data ?? []).slice(0, DEFAULT_MAX_ITEMS), [data]);
  const { collections: withCovers } = useCollectionCovers(visible);

  const collections = useMemo(() => withCovers.map(toCardData), [withCovers]);

  const handleCollectionClick = (collection: CollectionCardData) => {
    // TODO: Navigate to collection detail once a route exists
    logger.debug('[MyCollectionsWidget] My collection clicked', { collectionId: collection.id });
  };

  const handleCreateCollection = () => {
    // TODO: Navigate to create collection
    logger.debug('[MyCollectionsWidget] Create collection clicked');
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
