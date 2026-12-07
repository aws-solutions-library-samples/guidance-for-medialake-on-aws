import { useMemo, useState } from 'react';
import { createFileRoute, useNavigate, useRouterState } from '@tanstack/react-router';
import { Plus } from 'lucide-react';
import { clsx } from 'clsx';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import type { CollectionCardData } from '@/shared/components/cards';
import { CollectionShowcase } from '@/shared/components/collections/CollectionShowcase';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { AppScrollProvider } from '@/shared/components/layout/AppScrollContext';
import { TreePanel } from '@/features/navigation-tree';
import { useInfiniteCollections, useCollectionCovers } from '@/features/collections';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { useCollectionOwners } from '@/features/collections/hooks/useCollectionOwners';
import type { CollectionFilters, CollectionSortField } from '@/features/collections/types';
import { CollectionFormDialog, CollectionToolbar } from '@/features/collections/components';
import { useSortDirection, useSortField } from '@/stores/cardPreferencesStore';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { PermissionGate } from '@/authorization';

export const Route = createFileRoute('/_layout/collections/all')({
  component: AllCollectionsPage,
});

type ExtraFilters = Pick<CollectionFilters, 'collectionTypeId' | 'creationSource' | 'rootOnly'>;

/**
 * The shared sort store speaks asset fields; the collections route accepts four. An
 * unlisted field falls back to the default rather than travelling to the API, because the
 * API now REJECTS a sort field it does not support — so forwarding `size` (set while the
 * user was on /assets, since the preference is global) would turn a page load into a 400.
 */
const SORT_FIELD_TO_API: Partial<Record<string, CollectionSortField>> = {
  name: 'name',
  dateCreated: 'createdAt',
  dateModified: 'updatedAt',
  assetCount: 'assetCount',
};

/**
 * All Collections.
 *
 * The shell is the assets page's shell, deliberately: same header block, same control-bar
 * row, same divider, same content offset. Two browse pages that differ by a few pixels of
 * padding look like a bug, and this one had diverged into its own layout.
 *
 * Data concerns live here — search, filters and sort — because every one is applied
 * SERVER-SIDE and therefore has to travel with the query. Appearance (view mode, card
 * size, visible fields) is user preference, read directly from the store by the toolbar
 * and the showcase.
 *
 * The tree sits inside the content row rather than wrapping the page, which is what makes
 * its top edge line up with the first collection instead of with the page title. It moved
 * here from the layout route; expansion state lives in a module-level store, so it
 * survives the unmount when you navigate to a collection.
 */
function AllCollectionsPage() {
  const { t } = useI18n(['collections', 'common']);
  const navigate = useNavigate();
  const [isCreateOpen, setCreateOpen] = useState(false);

  // The page's only scrolling region, handed to the virtualized grid below. Held in state
  // via a callback ref because the grid needs the ELEMENT, not a ref object.
  const [scroller, setScroller] = useState<HTMLDivElement | null>(null);

  const [search, setSearch] = useState('');
  const [filters, setFilters] = useState<ExtraFilters>({});

  // Sort comes from the shared preference store, so it is the same control as every other
  // browse surface.
  const sortField = useSortField();
  const sortDirection = useSortDirection();
  const sortBy = SORT_FIELD_TO_API[sortField] ?? 'updatedAt';

  // Highlight whichever collection the detail route is showing.
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const match = /^\/collections\/([^/]+)$/.exec(pathname);
  const selectedId = match && match[1] !== 'all' && match[1] !== 'types' ? match[1] : null;

  // Debounced, because the query key is the filter set: typing "marketing" against the raw
  // value issues nine list requests, each a backed query, and the earlier eight are
  // discarded. 300ms matches the other search surfaces in the app.
  const debouncedSearch = useDebouncedValue(search.trim(), 300);

  // INFINITE, not a single list call. `useCollections` sends no limit, so the route applies
  // its default of 50 and there is no second page — a tenant with more than 50 collections
  // silently saw only 50, with no load-more affordance and a count label that reported the
  // page size as the total.
  const { data, isLoading, hasNextPage, isFetchingNextPage, fetchNextPage } =
    useInfiniteCollections({
      search: debouncedSearch || undefined,
      ...filters,
      sortBy,
      sortOrder: sortDirection,
    });

  const loaded = useMemo(() => data?.pages.flatMap((page) => page.data.items) ?? [], [data]);

  // Covers are stored as asset REFERENCES, so they have to be resolved to URLs.
  const { collections: withCovers } = useCollectionCovers(loaded);
  // The list route returns ownerId, not a name — resolve it or omit the field.
  const withOwners = useCollectionOwners(withCovers);

  const collections: CollectionCardData[] = useMemo(
    () =>
      withOwners.map((c) => ({
        ...c,
        id: c.collectionId,
        // An unresolved owner stays nameless so the card omits the field rather than
        // printing a uuid.
        owner: c.owner ?? { id: '', name: '' },
        coverImage: (c as { coverImage?: string }).coverImage,
      })),
    [withOwners]
  );

  const isFiltered = debouncedSearch.length > 0 || Object.values(filters).some(Boolean);

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="collections" onReset={reset}>
          {/*
            A FIXED SHELL. The header, the control bar and the divider do not move; the
            collections beside the tree are the only thing that scrolls.

            The height is explicit rather than `h-full` because `<main>` has no definite
            height of its own — it is `flex-1` in a container that does not constrain it, so
            `h-full` resolves to "as tall as my content" and the shell grows instead of
            scrolling internally. That is what made the whole document scroll: the page grew,
            main grew with it (3513px for 69 collections), and every fixed or sticky trick
            for the tree was working around a page that should never have been taller than
            the viewport.

            6rem = main's own `pt-20` (80px, clearing the fixed top bar) plus its 16px bottom
            padding. Stable, and independent of content — which is what stops the panel
            shifting after load. The one case it under-measures is the tenant-context banner
            that renders above the outlet in a switched tenant; that adds a small page scroll
            rather than breaking the layout.
          */}
          <div className="w-full h-[calc(100vh-6rem)] flex flex-col overflow-hidden animate-fade-in">
            {/* Page header — same block and spacing as /assets. */}
            <div
              className="flex shrink-0 items-start gap-2 px-2 sm:px-3 md:px-4 py-4"
              data-onboarding="collections-header"
            >
              <div className="min-w-0 flex-1">
                <h1 className="text-xl sm:text-2xl md:text-3xl font-semibold text-text">
                  {t('TITLE')}
                </h1>
                <p className="mt-1 text-sm text-text-secondary">{t('SUBTITLE')}</p>
              </div>
              <PermissionGate action="create" subject="Collection">
                <Button
                  variant="primary"
                  size="sm"
                  onPress={() => setCreateOpen(true)}
                  data-testid="create-collection"
                  data-onboarding="collections-new"
                >
                  <Plus className="mr-1 h-4 w-4" />
                  {t('ACTIONS.CREATE')}
                </Button>
              </PermissionGate>
            </div>

            <CollectionToolbar
              className="shrink-0"
              search={search}
              onSearchChange={setSearch}
              filters={filters}
              onFiltersChange={setFilters}
              resultCount={isLoading ? undefined : collections.length}
              resultCountIsPartial={hasNextPage}
            />

            <div
              className={clsx(
                'h-px mb-4 shrink-0',
                'bg-gradient-to-r from-transparent via-[var(--color-text)]/20 to-transparent'
              )}
              role="separator"
              aria-hidden="true"
            />

            {/* Content row. `min-h-0` is the load-bearing class: a `flex-1` child refuses
                to shrink below its content height without it, so the row grew to fit every
                card, took the shell with it, and pushed the scroll onto the document — the
                cause of the page moving when there was nothing to scroll. */}
            <div className="flex min-h-0 w-full flex-1 gap-4 animate-fade-in-up">
              <TreePanel
                selectedId={selectedId}
                onSelect={(id) =>
                  navigate({ to: '/collections/$collectionId', params: { collectionId: id } })
                }
                onCreate={() => setCreateOpen(true)}
              />

              {/* The single scroll region. The virtualized grid resolves its scroller from
                  AppScrollContext, which the app shell sets to `<main>`; overriding it here
                  points the virtualizer at the element that actually scrolls. Without the
                  override it measures main — which never scrolls — and rows never come into
                  view. */}
              <div
                ref={setScroller}
                className="min-h-0 min-w-0 flex-1 overflow-y-auto scrollbar-thin [scrollbar-gutter:stable]"
                data-testid="collections-scroll-region"
                data-onboarding="collections-grid"
              >
                <AppScrollProvider value={scroller}>
                  <CollectionShowcase
                    collections={collections}
                    screenContext="collections"
                    isLoading={isLoading}
                    hasNextPage={hasNextPage}
                    isFetchingNextPage={isFetchingNextPage}
                    onLoadMore={() => void fetchNextPage()}
                    // Distinguish "nothing matches" from "nothing exists": the fix for each
                    // is different, and a single message sends people looking in the wrong
                    // place.
                    emptyMessage={isFiltered ? t('NO_SEARCH_RESULTS') : t('EMPTY')}
                  />
                </AppScrollProvider>
              </div>
            </div>
          </div>

          <CollectionFormDialog isOpen={isCreateOpen} onClose={() => setCreateOpen(false)} />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
