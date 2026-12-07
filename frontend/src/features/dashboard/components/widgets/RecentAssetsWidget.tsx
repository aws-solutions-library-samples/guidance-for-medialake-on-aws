/**
 * RecentAssetsWidget Component
 *
 * Displays recently ingested assets sorted by date, backed by the search index
 * (`POST /search` sorted by createdAt desc). Note the index lags ingestion slightly —
 * a subtle note below the grid sets expectations.
 *
 * The blended `/search` resource returns timeline moments as well as assets, so this
 * widget filters to `documentKind === 'asset'`: a transcript line is not a "recent
 * asset", and a moment carries none of the fields a card renders.
 */

import { useMemo } from 'react';
import { Clock } from 'lucide-react';
import { useQuery, useQueryErrorResetBoundary } from '@tanstack/react-query';
import { api } from '@/shared/api';
import { CompactAssetCard, CardConfigProvider } from '@/shared/components/cards';
import type { AssetCardData } from '@/shared/components/cards';
import type { AssetType } from '@/features/assets/types';
import type { AssetSearchItem, SearchResponse } from '@/features/search/types';
import { EmptyState } from '../EmptyState';
import { WidgetContentGrid } from '../WidgetContentGrid';
import type { BaseWidgetProps } from '../../types';
import { useWidgetConfig } from '../../hooks/useWidgetConfig';
import { useNavigate } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { Button, Skeleton } from '@/shared/components/ui/primitives';

const FALLBACK_MAX_ITEMS = 20;

/**
 * Cell height: the 120px card PLUS its label line.
 *
 * `CompactAssetCard` renders a filename label under the media box by default,
 * so a 120px cell was shorter than the card it had to hold and the row spilled
 * past the grid's `overflow-hidden`. Matches MyRecentAssetsWidget's CELL_HEIGHT.
 */
const CELL_HEIGHT = 144;

// Map the backend media-type axis (asset_type) onto the card's AssetType union.
// Values outside the card union (caption/other) fall back to 'unknown'.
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

// Project an asset search hit onto the AssetCard data shape (mirrors the search
// route's mapping — media type as the label, unsigned thumbnail path).
const toCardData = (result: AssetSearchItem): AssetCardData => ({
  id: result.assetId,
  filename: result.title || result.assetId,
  fileType: result.assetType
    ? result.assetType.charAt(0).toUpperCase() + result.assetType.slice(1)
    : 'File',
  dateCreated: result.createdAt ?? '',
  dateModified: result.updatedAt ?? '',
  type: toAssetType(result.assetType),
  thumbnail: result.thumbnailPath ?? undefined,
  tags: result.tags,
});

/**
 * The logical field id the media-type facet is bound to in the seeded profile.
 *
 * A field ID, not a physical field name: the query builder resolves it through the
 * projection's activated bindings, so the old `asset_type` (the OpenSearch field) now
 * resolves to nothing and the filter would be dropped as unbound.
 */
const ASSET_TYPE_FIELD_ID = 'asset.assetType';

/**
 * Fetch the most recently ingested assets from the search index. A plain
 * (non-infinite) query — the widget only needs the first page.
 *
 * Over-fetches by one page-worth of slack and then keeps only assets, because the
 * blended resource ranks moments in the same list: an asset with a long transcript
 * could otherwise fill the window with its own segments.
 *
 * `assetTypes` is multi-value (the header filter is a multi-select). It needs no
 * comma-joining here: a facet selection on the blended resource is already a LIST,
 * and multiple values within one field are OR'd by the query builder — which is what
 * `assetType=video,image` was expressing on the old GET route.
 */
function useRecentAssets(options: { maxItems?: number; assetTypes?: string[] } = {}) {
  const { maxItems = FALLBACK_MAX_ITEMS, assetTypes = [] } = options;
  return useQuery({
    queryKey: ['dashboard', 'recent-assets', { maxItems, assetTypes }],
    queryFn: async () => {
      const response = await api.post<{ data: SearchResponse }>('search', {
        sort: 'createdAt',
        order: 'desc',
        pageSize: Math.min(maxItems * 2, 100),
        ...(assetTypes.length > 0
          ? { filters: { values: { [ASSET_TYPE_FIELD_ID]: assetTypes } } }
          : {}),
      });
      return response.data.items
        .filter((item): item is AssetSearchItem => item.documentKind === 'asset')
        .slice(0, maxItems);
    },
    staleTime: 60 * 1000, // 1 minute
  });
}

/**
 * Sort assets by ingestion date (most recent first).
 *
 * The widget's contract is "the X most recent assets, regardless of how old
 * they are" — so ordering is purely relative (newest-first) with no age floor.
 * A missing or unparseable `dateCreated` yields `NaN` from `getTime()`, and a
 * `NaN` comparison is falsy, which makes the sort order indeterminate and can
 * bump a genuinely-recent asset out of the top-X window. Treat such entries as
 * oldest (sort them to the end) so assets with a valid date always keep their
 * relative position and fill the visible slots first.
 */
function sortByDate(assets: AssetCardData[]): AssetCardData[] {
  const toTime = (value: string): number => {
    const time = new Date(value).getTime();
    return Number.isNaN(time) ? -Infinity : time;
  };
  return [...assets].sort((a, b) => toTime(b.dateCreated) - toTime(a.dateCreated)); // Descending
}

export function RecentAssetsWidget({ widgetId }: BaseWidgetProps) {
  const { t } = useI18n(['dashboard', 'common']);
  const navigate = useNavigate();
  const { reset } = useQueryErrorResetBoundary();
  const { getFilter } = useWidgetConfig(widgetId);

  const assetTypes = useMemo(() => getFilter<string[]>('assetType') ?? [], [getFilter]);

  const maxItems = useMemo(() => {
    const configured = getFilter<number>('maxItems');
    return typeof configured === 'number' && configured > 0 ? configured : FALLBACK_MAX_ITEMS;
  }, [getFilter]);

  const { data, isLoading, isError, refetch } = useRecentAssets({ maxItems, assetTypes });

  // Sort assets by date (most recent first) — the API already returns them
  // newest-first, but the sort keeps the invariant explicit and testable.
  const assets = useMemo(() => sortByDate((data ?? []).map(toCardData)), [data]);

  const handleAssetClick = (asset: AssetCardData) => {
    void navigate({
      to: '/assets/$assetId',
      params: { assetId: asset.id },
      search: { source: 'direct' },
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

  if (assets.length === 0) {
    return (
      <EmptyState
        icon={<Clock className="w-12 h-12" />}
        title={t('WIDGETS.RECENT_ASSETS.EMPTY_TITLE')}
        description={t('WIDGETS.RECENT_ASSETS.EMPTY_DESC')}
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
          {assets.map((asset) => (
            <CompactAssetCard key={asset.id} data={asset} onPress={() => handleAssetClick(asset)} />
          ))}
        </WidgetContentGrid>
      </CardConfigProvider>
      <p className="text-xs text-text-secondary px-4 pb-2 shrink-0">
        {t('WIDGETS.RECENT_ASSETS.INDEXING_NOTE')}
      </p>
    </div>
  );
}

// Export sort function for testing
export { sortByDate };
