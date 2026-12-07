/**
 * MyRecentAssetsWidget Component
 *
 * Displays assets the current user recently opened or edited, backed by the
 * me-service ring buffer (`GET /me/recent-assets` — recorded when the user
 * opens or edits an asset). Records carry a name/type snapshot; thumbnails
 * are enriched client-side through the assets API (stored URLs would expire).
 *
 * Each card carries a "Viewed/Edited {relative time}" caption. Entries whose
 * asset no longer exists (enrichment 404) are hidden and pruned from the
 * server-side history fire-and-forget. A "Clear history" control empties the
 * ring buffer (privacy).
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import { Eye } from 'lucide-react';
import { useQueryErrorResetBoundary } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { CompactAssetCard, CardConfigProvider } from '@/shared/components/cards';
import type { AssetCardData } from '@/shared/components/cards';
import type { AssetType } from '@/features/assets/types';
import {
  useMyRecentAssets,
  useClearRecentAssets,
  useRemoveRecentAsset,
} from '@/features/me/api/meHooks';
import type { RecentAsset } from '@/features/me/types/me.types';
import { EmptyState } from '../EmptyState';
import { WidgetContentGrid } from '../WidgetContentGrid';
import type { BaseWidgetProps } from '../../types';
import { useWidgetConfig } from '../../hooks/useWidgetConfig';
import { useAssetDisplayEnrichment } from '../../hooks/useFavoriteEnrichment';
import { useI18n } from '@/i18n';
import { formatRelativeTime } from '@/shared/utils';
import { Button, Dialog, Skeleton } from '@/shared/components/ui/primitives';

const FALLBACK_MAX_ITEMS = 20;

// Card (120px) + caption line, per WidgetContentGrid cell.
const CELL_HEIGHT = 144;

// Map the recorded media-type snapshot onto the card's AssetType union.
const ASSET_TYPE_MAP: Record<string, AssetType> = {
  video: 'video',
  audio: 'audio',
  image: 'image',
  document: 'document',
  caption: 'document',
  archive: 'archive',
  // model (GLB/OBJ/USD) and project (Blender) both render as static 3D cards.
  // Omitting them sent thumbnailed assets to FallbackRenderer, which ignores
  // data.thumbnail and shows a generic file icon.
  '3d': '3d',
  model: '3d',
  project: '3d',
};

const toAssetType = (assetType?: string): AssetType =>
  (assetType && ASSET_TYPE_MAP[assetType]) || 'unknown';

/** Project a recent-asset record (+ enrichment) onto the card data shape. */
const toCardData = (
  recent: RecentAsset,
  enrichment?: { displayName?: string; thumbnailUrl?: string }
): AssetCardData => ({
  id: recent.assetId,
  filename: recent.name || enrichment?.displayName || recent.assetId,
  fileType: recent.assetType
    ? recent.assetType.charAt(0).toUpperCase() + recent.assetType.slice(1)
    : 'File',
  dateCreated: recent.viewedAt,
  dateModified: recent.viewedAt,
  type: toAssetType(recent.assetType),
  thumbnail: enrichment?.thumbnailUrl,
});

export function MyRecentAssetsWidget({ widgetId }: BaseWidgetProps) {
  const { t } = useI18n(['dashboard', 'common']);
  const navigate = useNavigate();
  const { reset } = useQueryErrorResetBoundary();
  const { getFilter } = useWidgetConfig(widgetId);
  const clearRecentAssets = useClearRecentAssets();
  const { mutate: removeRecentAsset } = useRemoveRecentAsset();
  const [isClearOpen, setIsClearOpen] = useState(false);
  // Asset ids already pruned this session — a fire-and-forget DELETE must not
  // repeat while the (invalidated) list refetch is still in flight.
  const prunedIdsRef = useRef<Set<string>>(new Set());

  const maxItems = useMemo(() => {
    const configured = getFilter<number>('maxItems');
    return typeof configured === 'number' && configured > 0 ? configured : FALLBACK_MAX_ITEMS;
  }, [getFilter]);

  const { data, isLoading, isError, refetch } = useMyRecentAssets({ pageSize: maxItems });

  const recentAssets = useMemo(() => data ?? [], [data]);
  const { byItemId, notFoundIds, unavailableIds } = useAssetDisplayEnrichment(
    recentAssets.map((r) => r.assetId)
  );

  // Prune entries whose asset is confirmed gone (404) so they stop occupying
  // ring-buffer slots (idempotent DELETE, once per id).
  useEffect(() => {
    for (const assetId of notFoundIds) {
      if (prunedIdsRef.current.has(assetId)) continue;
      prunedIdsRef.current.add(assetId);
      removeRecentAsset({ assetId });
    }
  }, [notFoundIds, removeRecentAsset]);

  // Hide anything the caller cannot open (deleted assets surface as 403
  // through the fail-closed edge authorizer, genuine 404s too).
  const visibleRecents = useMemo(
    () => recentAssets.filter((r) => !unavailableIds.has(r.assetId)),
    [recentAssets, unavailableIds]
  );

  const handleAssetClick = (asset: AssetCardData) => {
    void navigate({
      to: '/assets/$assetId',
      params: { assetId: asset.id },
      search: { source: 'direct' },
    });
  };

  const handleClear = () => {
    clearRecentAssets.mutate(undefined, {
      onSettled: () => setIsClearOpen(false),
    });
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

  if (visibleRecents.length === 0) {
    return (
      <EmptyState
        icon={<Eye className="w-12 h-12" />}
        title={t('WIDGETS.MY_RECENT_ASSETS.EMPTY_TITLE')}
        description={t('WIDGETS.MY_RECENT_ASSETS.EMPTY_DESC')}
        action={{
          label: t('WIDGETS.MY_RECENT_ASSETS.BROWSE_ASSETS'),
          onClick: () => void navigate({ to: '/assets' }),
        }}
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
          {visibleRecents.map((recent) => {
            const asset = toCardData(recent, byItemId.get(recent.assetId));
            const touchedAt = formatRelativeTime(recent.viewedAt);
            const caption =
              recent.action === 'edited'
                ? t('WIDGETS.MY_RECENT_ASSETS.EDITED_AT', { time: touchedAt })
                : t('WIDGETS.MY_RECENT_ASSETS.VIEWED_AT', { time: touchedAt });
            return (
              <div key={recent.assetId} className="h-full flex flex-col gap-1 min-h-0">
                <div className="flex-1 min-h-0">
                  <CompactAssetCard data={asset} onPress={() => handleAssetClick(asset)} />
                </div>
                <p className="text-xs text-text-secondary truncate shrink-0 px-0.5" title={caption}>
                  {caption}
                </p>
              </div>
            );
          })}
        </WidgetContentGrid>
      </CardConfigProvider>

      <div className="flex justify-end px-4 pb-2 shrink-0">
        <Button
          variant="ghost"
          size="sm"
          className="text-xs text-text-secondary"
          onPress={() => setIsClearOpen(true)}
        >
          {t('WIDGETS.MY_RECENT_ASSETS.CLEAR_HISTORY')}
        </Button>
      </div>

      {/* Clear-history confirmation. The Dialog primitive owns the padding (p-6);
          this section adds none of its own. */}
      <Dialog
        isOpen={isClearOpen}
        onClose={() => setIsClearOpen(false)}
        size="sm"
        aria-label={t('WIDGETS.MY_RECENT_ASSETS.CLEAR_HISTORY')}
      >
        <div className="flex flex-col gap-3">
          <h3 className="text-lg font-semibold">{t('WIDGETS.MY_RECENT_ASSETS.CLEAR_HISTORY')}</h3>
          <p className="text-sm text-text-secondary">
            {t('WIDGETS.MY_RECENT_ASSETS.CLEAR_CONFIRM')}
          </p>
          <div className="flex gap-3">
            <Button variant="ghost" onPress={() => setIsClearOpen(false)} className="flex-1">
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              variant="danger"
              onPress={handleClear}
              isDisabled={clearRecentAssets.isPending}
              className="flex-1"
            >
              {t('common:ACTIONS.DELETE')}
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
