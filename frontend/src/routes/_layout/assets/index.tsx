import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { clsx } from 'clsx';
import { useMemo } from 'react';
import { z } from 'zod';
import { AssetShowcase } from '@/shared/components/assets';
import { AppearanceDropdown, FieldsDropdown, SortDropdown } from '@/shared/components/cards';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { Button } from '@/shared/components/ui/primitives';
import {
  ASSET_BROWSE_DEFAULT_SORT,
  ASSET_BROWSE_SORT_FIELDS,
  availableBrowseSorts,
  isSearchProfileUnavailable,
  resolveServerSort,
  serverFieldsFor,
  useAssetBrowse,
  type AssetBrowseSortField,
} from '@/features/assets/api/browse';
import { transformSearchResultToCardData } from '@/features/assets/utils/transformAsset';
import { useSearchCapabilities } from '@/features/search/api';
import type { AssetSearchItem } from '@/features/search/types';
import { useAssetFields, useViewMode } from '@/stores/cardPreferencesStore';
import { useI18n } from '@/i18n';

/**
 * The page's order lives in the ADDRESS, not the shared card preference, so the assets
 * page can default to newest-first without changing the sort of collections or search,
 * and a sorted view is shareable. Both keys are optional: a bare `/assets` link is the
 * default order.
 */
const assetsSearchSchema = z.object({
  sort: z
    .enum(ASSET_BROWSE_SORT_FIELDS as [AssetBrowseSortField, ...AssetBrowseSortField[]])
    .optional()
    .catch(undefined),
  order: z.enum(['asc', 'desc']).optional().catch(undefined),
  /** Forwarded to the server as `q`, narrowing the browse by keyword. */
  q: z.string().optional().catch(undefined),
});

export const Route = createFileRoute('/_layout/assets/')({
  validateSearch: assetsSearchSchema,
  component: AssetsPage,
});

function AssetsPage() {
  const { t } = useI18n(['assets', 'search', 'common']);
  const viewMode = useViewMode();
  const visibleFields = useAssetFields();
  const urlState = Route.useSearch();
  const navigate = useNavigate({ from: Route.fullPath });

  const { data: capabilities, isPending: capabilitiesPending } = useSearchCapabilities();
  const sortable = availableBrowseSorts(capabilities);

  // A sort the profile cannot serve (a "Name" link opened against a profile with no title
  // sort) falls back to the default rather than sending a sort the server would refuse.
  const requestedField = urlState.sort ?? ASSET_BROWSE_DEFAULT_SORT.field;
  const fellBack = !sortable.includes(requestedField);
  const sortField = fellBack ? ASSET_BROWSE_DEFAULT_SORT.field : requestedField;
  // Dates read newest-first by default, names A→Z.
  const sortOrder =
    (!fellBack && urlState.order) ||
    (sortField === 'name' ? 'asc' : ASSET_BROWSE_DEFAULT_SORT.order);
  const serverSort = resolveServerSort(sortField, capabilities) ?? 'createdAt';

  const fields = useMemo(() => serverFieldsFor(visibleFields), [visibleFields]);

  const {
    data,
    fetchNextPage,
    hasNextPage,
    isFetchingNextPage,
    isFetchNextPageError,
    isPending,
    isError,
    error,
    refetch,
  } = useAssetBrowse(
    {
      sort: serverSort,
      order: sortOrder,
      fields,
      params: urlState.q ? { q: urlState.q } : undefined,
    },
    // "Name" is a profile-bound sort, so it is only knowable once capabilities answer.
    // Without this a `?sort=name` link first fetched (and showed) newest-first, then
    // refetched by name a moment later. Date sorts never wait.
    { enabled: urlState.sort !== 'name' || !capabilitiesPending }
  );

  // Only a FIRST-page failure replaces the grid. A failed next page or background refetch
  // keeps what is already loaded on screen; the next-page failure gets an inline retry.
  const initialLoadError = isError && !data;

  // Memoized: a fresh array identity every render would churn the grid's item tracking
  // (entry-animation replay, row rechunking) on unrelated re-renders. The narrowing is
  // defensive — the request asks for assets only, so a non-asset row is not expected.
  const cards = useMemo(
    () =>
      data?.pages
        .flatMap((page) => page.items)
        .filter((item): item is AssetSearchItem => item.documentKind === 'asset')
        .map(transformSearchResultToCardData) ?? [],
    [data]
  );

  // One handler for the sort menu AND the table headers. `null` is a header's third
  // click (sort cleared): the address drops its sort and the page returns to the default
  // order rather than to an unordered list, which a server-sorted browse cannot show.
  const onSortChange = (next: { field: string; direction: 'asc' | 'desc' } | null) => {
    void navigate({
      search: (prev) => {
        if (next) {
          return { ...prev, sort: next.field as AssetBrowseSortField, order: next.direction };
        }
        const rest = { ...prev };
        delete rest.sort;
        delete rest.order;
        return rest;
      },
      replace: true,
    });
  };

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="assets" onReset={reset}>
          <div className="w-full h-full flex flex-col animate-fade-in">
            {/* Page header — this is a browse page, not a search-results page */}
            <div className="px-2 sm:px-3 md:px-4 py-4" data-onboarding="assets-header">
              <h1 className="text-xl sm:text-2xl md:text-3xl font-semibold text-text">
                {t('TITLE')}
              </h1>
              <p className="mt-1 text-sm text-text-secondary">{t('SUBTITLE')}</p>
            </div>

            {/* Control Bar */}
            <div className="flex items-center gap-2 px-2 sm:px-3 md:px-4 py-2">
              <div
                className="ml-auto flex items-center gap-2"
                data-onboarding="assets-view-controls"
              >
                <FieldsDropdown />
                {/* Table view sorts via its own column headers. */}
                {viewMode !== 'table' && (
                  <SortDropdown
                    availableFields={sortable}
                    value={{ field: sortField, direction: sortOrder }}
                    onChange={onSortChange}
                  />
                )}
                <AppearanceDropdown />
              </div>
            </div>

            {/* Elegant Divider */}
            <div
              className={clsx(
                'h-px mb-4',
                'bg-gradient-to-r from-transparent via-[var(--color-text)]/20 to-transparent'
              )}
              role="separator"
              aria-hidden="true"
            />

            {/* Asset Showcase — virtualized grid in SERVER order (OpenSearch) */}
            <div className="flex-1 w-full animate-fade-in-up" data-onboarding="assets-grid">
              {initialLoadError ? (
                <div
                  className="flex flex-col items-center justify-center gap-3 py-16 text-center"
                  role="alert"
                  data-testid="assets-browse-error"
                >
                  <p className="text-sm text-text-secondary max-w-md">
                    {isSearchProfileUnavailable(error)
                      ? t('search:RESULTS.PROFILE_UNAVAILABLE')
                      : t('BROWSE.LOAD_FAILED')}
                  </p>
                  {!isSearchProfileUnavailable(error) && (
                    <Button variant="secondary" size="sm" onPress={() => void refetch()}>
                      {t('common:ACTIONS.RETRY')}
                    </Button>
                  )}
                </div>
              ) : (
                <>
                  <AssetShowcase
                    assets={cards}
                    screenContext="assets"
                    serverOrdered
                    sort={{ field: sortField, direction: sortOrder }}
                    sortableFields={sortable}
                    onSortChange={onSortChange}
                    // `isPending`, not `isLoading`: a query held back for capabilities is
                    // pending without loading, and must show the skeleton, not "No assets".
                    isLoading={isPending}
                    hasNextPage={hasNextPage}
                    isFetchingNextPage={isFetchingNextPage}
                    onLoadMore={() => void fetchNextPage()}
                  />
                  {isFetchNextPageError && (
                    <div
                      className="flex items-center justify-center gap-3 py-4"
                      role="alert"
                      data-testid="assets-browse-next-page-error"
                    >
                      <p className="text-sm text-text-secondary">{t('BROWSE.LOAD_FAILED')}</p>
                      <Button variant="secondary" size="sm" onPress={() => void fetchNextPage()}>
                        {t('common:ACTIONS.RETRY')}
                      </Button>
                    </div>
                  )}
                </>
              )}
            </div>
          </div>
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
