/**
 * FavoritesWidget Component
 *
 * Displays the user's favorited items (assets, collections, …) from the
 * `/me/favorites` API as compact asset cards — the same presentation as
 * Recently Ingested — with a caption line carrying the item type and the date
 * it was favorited.
 *
 * Favorites don't carry display metadata, so the widget enriches them
 * client-side through the owning resource APIs (asset name + thumbnail,
 * collection name + cover). Items with no resolvable thumbnail fall back to the
 * card's generic file icon; their type still reads from the caption.
 *
 * Content uses the horizontal-fill grid (WidgetContentGrid) — rows are sized
 * to the widget height and items flow left-to-right, column-by-column, with
 * horizontal scroll on overflow (no vertical clipping).
 */

import { useMemo } from 'react';
import { Heart } from 'lucide-react';
import { useQueryErrorResetBoundary } from '@tanstack/react-query';
import { useFavorites } from '@/features/me/api/meHooks';
import type { Favorite, FavoriteItemType } from '@/features/me/types/me.types';
import { CompactAssetCard, CardConfigProvider } from '@/shared/components/cards';
import type { AssetCardData } from '@/shared/components/cards';
import type { AssetType } from '@/features/asset-detail/types';
import { useWidgetConfig } from '../../hooks/useWidgetConfig';
import { useFavoriteEnrichment } from '../../hooks/useFavoriteEnrichment';
import { EmptyState } from '../EmptyState';
import { WidgetContentGrid } from '../WidgetContentGrid';
import type { BaseWidgetProps } from '../../types';
import { useI18n } from '@/i18n';
import { useNavigate } from '@tanstack/react-router';
import { COLLECTION_DETAIL_ROUTE } from '@/features/collections/paths';
import { formatDate } from '@/shared/utils';
import { Button, Skeleton } from '@/shared/components/ui/primitives';

const DEFAULT_MAX_ITEMS = 10;

// Card (120px) + caption line, per WidgetContentGrid cell.
const CELL_HEIGHT = 144;

const ITEM_TYPE_LABEL_KEYS: Record<FavoriteItemType, string> = {
  asset: 'WIDGETS.FAVORITES.ITEM_TYPES.ASSET',
  collection: 'WIDGETS.FAVORITES.ITEM_TYPES.COLLECTION',
  workflow: 'WIDGETS.FAVORITES.ITEM_TYPES.WORKFLOW',
  entity: 'WIDGETS.FAVORITES.ITEM_TYPES.ENTITY',
  search: 'WIDGETS.FAVORITES.ITEM_TYPES.SEARCH',
};

/**
 * Project a favorite onto the card data shape.
 *
 * `assetType` comes from the enrichment lookup and is passed straight through so
 * a favorited asset renders with the same card renderer as Recently Ingested —
 * `FallbackRenderer` ignores `data.thumbnail` entirely, so forcing a type here
 * (the previous behaviour) threw away a perfectly good thumbnail for every
 * non-image asset. Favorite types with no owning-asset lookup (collection,
 * workflow, entity, search) still fall back to `image` when the enrichment found
 * a cover, else `unknown` for the card's generic icon.
 */
const toCardData = (
  favorite: Favorite,
  displayName: string,
  typeLabel: string,
  thumbnailUrl?: string,
  assetType?: AssetType
): AssetCardData => ({
  id: favorite.itemId,
  filename: displayName,
  fileType: typeLabel,
  dateCreated: favorite.addedAt,
  dateModified: favorite.addedAt,
  type: assetType ?? (thumbnailUrl ? 'image' : 'unknown'),
  thumbnail: thumbnailUrl,
});

export function FavoritesWidget({ widgetId }: BaseWidgetProps) {
  const { t } = useI18n(['dashboard', 'common']);
  const navigate = useNavigate();
  const { reset } = useQueryErrorResetBoundary();
  const { getFilter } = useWidgetConfig(widgetId);
  const { data, isLoading, isError, refetch } = useFavorites();

  const maxItems = useMemo(() => {
    const configured = getFilter<number>('maxItems');
    return typeof configured === 'number' && configured > 0 ? configured : DEFAULT_MAX_ITEMS;
  }, [getFilter]);

  // Newest first, capped to the widget's item budget.
  const favorites = useMemo(() => {
    if (!data) return [];
    return [...data]
      .sort((a, b) => new Date(b.addedAt).getTime() - new Date(a.addedAt).getTime())
      .slice(0, maxItems);
  }, [data, maxItems]);

  // Resolve display names + thumbnails from the owning resource APIs.
  const { byItemId } = useFavoriteEnrichment(favorites);

  const handleFavoriteClick = (favorite: Favorite) => {
    // Assets open their detail surface directly; collections open their own page;
    // the other favorite types have no per-item detail route yet, so land on the section.
    switch (favorite.itemType) {
      case 'asset':
        void navigate({
          to: '/assets/$assetId',
          params: { assetId: favorite.itemId },
          search: { source: 'direct' },
        });
        break;
      case 'collection':
        void navigate({
          to: COLLECTION_DETAIL_ROUTE,
          params: { collectionId: favorite.itemId },
        });
        break;
      case 'workflow':
        void navigate({ to: '/workflows' });
        break;
      case 'entity':
        void navigate({ to: '/entities' });
        break;
      case 'search':
        void navigate({ to: '/search' });
        break;
    }
  };

  if (isLoading) {
    return (
      <div className="h-full p-4 grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-3">
        {Array.from({ length: 4 }).map((_, i) => (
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

  if (favorites.length === 0) {
    return (
      <EmptyState
        icon={<Heart className="w-12 h-12" />}
        title={t('WIDGETS.FAVORITES.EMPTY_TITLE')}
        description={t('WIDGETS.FAVORITES.EMPTY_DESC')}
      />
    );
  }

  return (
    <div className="h-full flex flex-col">
      <CardConfigProvider
        screenContext="dashboard-widget"
        sizeMode="fixed"
        fixedConfig={{ size: 'small', interactionMode: 'minimal' }}
      >
        <WidgetContentGrid cardHeight={CELL_HEIGHT} gap={12} className="flex-1 min-h-0">
          {favorites.map((favorite) => {
            const typeLabel = t(
              ITEM_TYPE_LABEL_KEYS[favorite.itemType] ?? ITEM_TYPE_LABEL_KEYS.asset
            );
            const enrichment = byItemId.get(favorite.itemId);
            const displayName =
              favorite.displayName ??
              enrichment?.displayName ??
              favorite.metadata?.note ??
              t('WIDGETS.FAVORITES.UNTITLED', { type: typeLabel });
            const thumbnailUrl = favorite.thumbnailUrl ?? enrichment?.thumbnailUrl;
            const card = toCardData(
              favorite,
              displayName,
              typeLabel,
              thumbnailUrl,
              enrichment?.assetType
            );
            const caption = `${typeLabel} · ${formatDate(favorite.addedAt)}`;

            return (
              <div key={favorite.favoriteId} className="h-full flex flex-col gap-1 min-h-0">
                <div className="flex-1 min-h-0">
                  <CompactAssetCard data={card} onPress={() => handleFavoriteClick(favorite)} />
                </div>
                <p className="text-xs text-text-secondary truncate shrink-0 px-0.5" title={caption}>
                  {caption}
                </p>
              </div>
            );
          })}
        </WidgetContentGrid>
      </CardConfigProvider>
    </div>
  );
}
