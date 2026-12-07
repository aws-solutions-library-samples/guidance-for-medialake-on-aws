/**
 * The templates catalog surface.
 *
 * The state split, exactly: TanStack Query owns the listing, one
 * Zustand store owns the ephemeral surface state (rail collapse, facet
 * selections), and the DataGrid owns its own view state. The
 * search box is local because it is debounced into the query and has no life
 * beyond this component.
 *
 * The page renders the server's answers verbatim — facet counts, both result
 * totals, the sort it actually applied, and whether it degraded. It computes none
 * of them. Sorting is inline in the column headers (the models-page
 * pattern): a header click maps to a server `sort`/`order` and refetches. The
 * only ordering decision the page makes is presentational — deprecated entries
 * are demoted within the rendered page, and only under the default order.
 *
 * The catalog is one list; `content_type` is a facet on the listing, rendered as
 * a sortable column alongside kind, category and tags. Only the axes without a
 * column (required integrations) remain as filter dropdowns.
 */
import { useCallback, useMemo, useState } from 'react';
import { useNavigate } from '@tanstack/react-router';
import type { SortingState } from '@tanstack/react-table';
import { motion } from 'framer-motion';

import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import {
  AppliedFilterChips,
  FilterBar,
  FilterField,
  FilterMultiSelect,
  type AppliedFilterChip,
} from '@/shared/components/filters';
import { PageHeader } from '@/shared/components/layout';
import {
  DataGrid,
  DataGridToolbar,
  serverSortParams,
  useDataGrid,
  type ServerAdapter,
  type SortableColumnLike,
} from '@/shared/components/ui/data-grid';
import { Input, Surface, Tab, TabList, Tabs } from '@/shared/components/ui/primitives';

import { useCatalogList } from './api';
import { buildCatalogColumns } from './components/catalogColumns';
import { CatalogEmptyState } from './components/CatalogEmptyState';
import { DegradedBanner } from './components/DegradedBanner';
import { FeaturedPackagesRail } from './components/FeaturedPackagesRail';
import { ImportsView } from './components/ImportsView';
import { InstallationsView } from './components/InstallationsView';
import { rankDeprecatedLast } from './config/catalogBadges';
import {
  CATALOG_INITIAL_COLUMN_VISIBILITY,
  CATALOG_ROW_ESTIMATE,
} from './config/catalogListConfig';
import { useAppliedFacets, useTemplatesSurfaceActions } from './stores/surfaceStore';
import { entryId } from './types';
import type { CatalogEntry, CatalogSort, CatalogSortOrder, FacetAxis } from './types';

/**
 * The catalog's default order is `content_type_name` — packages before resources,
 * alphabetical within each — and no column expresses it, so the grid starts with an
 * EMPTY sort state.
 *
 * Empty rather than pointing at Name: a two-key order shown as "sorted by Name"
 * would put an ascending arrow on a header that only explains half of what you are
 * looking at. Clicking any sortable header replaces the composite with that single
 * axis, which is the honest trade — you asked for one column, you get one column.
 */
const DEFAULT_SORTING: SortingState = [];

/**
 * The default order is the SERVER's, and the client does not name it.
 *
 * With no column sorted the query omits `sort` entirely rather than sending
 * `content_type_name`, and that is a deliberate decoupling: naming the axis makes
 * the frontend refuse to work against any deployment that predates it — verified,
 * not theorised, because sending it against the current deployed API returns
 * `400`. Omitting it means an older backend applies its own default and a newer one
 * applies the composite, with no lockstep deploy either way.
 *
 * The applied axis still comes back in `meta.summary.sort`, so the surface renders
 * what the server actually did rather than what it hoped for.
 */

/**
 * The anchor the rail's "browse all" link targets.
 *
 * A native in-page `href="#…"` rather than a scripted scroll, deliberately: the
 * browser moves focus as well as the viewport, and `index.css` already forces
 * `scroll-behavior: auto` under `prefers-reduced-motion`, so the reduced-motion
 * case needs no JS at all. A `scrollIntoView` call would need both handled by hand.
 */
const GRID_ANCHOR_ID = 'templates-all-entries';

/**
 * Translate the grid's sort state into the listing's `sort`/`order` params.
 *
 * The column→axis mapping lives on each column's `meta.sortField`; `satisfies
 * CatalogSort` at those declaration sites is what makes the narrowing here sound.
 * An unresolvable sort falls back to `name`, which is the listing's documented
 * default and what `DEFAULT_SORTING` seeds.
 */
function sortToParams(
  sorting: SortingState,
  columns: readonly SortableColumnLike[]
): { sort?: CatalogSort; order?: CatalogSortOrder } {
  const sort = serverSortParams<CatalogSort>(sorting, columns);
  // No column sorted -> say nothing and let the server's default stand.
  if (!sort) return {};
  return { sort: sort.field, order: sort.order };
}

/**
 * Facet axes offered in the filter bar.
 *
 * These duplicate columns, and that is deliberate rather than an oversight: a
 * column *sorts*, a filter *narrows*, and they are different operations on the same
 * axis. This list was briefly cut to one axis on the reasoning that offering an
 * axis twice made the bar "a second, disagreeing home" for it — but the two places
 * cannot disagree, because both read the same server-provided facet counts and
 * write the same `selections` state. The sibling grids settle it: users filters by
 * status while showing a status column, and pipelines does the same with triggers.
 *
 * `kind` and `tags` stay out. They are high-cardinality — every resource kind and
 * every author-chosen tag — so as dropdowns they are long lists nobody scans, and
 * the column plus free-text search covers them.
 *
 * **Status is absent because the server has no such axis.** The closed enum in
 * `domain/facets.py` is content_type / kind / category / tags /
 * required_integration, plus a reserved `origin`. The Status column is derived
 * client-side from `publicationState`, `availabilityState` and `imported`; filtering
 * on it would either need a new facet axis (enum member, doc field, projection,
 * reindex) or a client-side filter, and a client-side filter over a cursor-paginated
 * list answers "no results" for rows sitting on a page that was never loaded.
 *
 * Order is this list's, not the server's: the fields are rendered in the order
 * declared here so a change in the response's facet ordering cannot move a control
 * out from under someone mid-session.
 */
const FILTER_BAR_AXES: readonly FacetAxis[] = ['content_type', 'category', 'required_integration'];

/**
 * Rows requested per page.
 *
 * The server's ceiling (`MAX_PAGE_SIZE`) is 100 and the default was 20, so the
 * catalog fetched five times to show what one request could. At 100 the whole
 * shipped library arrives in a single page, which also means the facet counts and
 * the row set agree on first paint instead of after four more round trips.
 */
const CATALOG_PAGE_SIZE = 100;

export type TemplatesView = 'catalog' | 'imports' | 'installed';

export interface TemplatesCatalogPageProps {
  /** Which half of the page is showing. Address-carried (`?view=`). */
  view?: TemplatesView;
  onViewChange?: (view: TemplatesView) => void;
}

export function TemplatesCatalogPage({
  view = 'catalog',
  onViewChange,
}: TemplatesCatalogPageProps) {
  const { t } = useI18n(['templates', 'common']);
  const navigate = useNavigate();

  const [search, setSearch] = useState('');
  // The grid's sort state is the source of truth; it serializes into the query.
  const [sorting, setSorting] = useState<SortingState>(DEFAULT_SORTING);

  const selections = useAppliedFacets();
  const { setAppliedAxis, toggleApplied, clearApplied } = useTemplatesSurfaceActions();

  // Debounced into the query key; the grid never filters client-side. Delay comes
  // from deployment config via the shared hook — see `useDebouncedValue`.
  const debouncedQ = useDebouncedValue(search.trim());

  // Declared before `query`: the sort->params translation reads `meta.sortField`
  // off these columns, so the column set is an input to the query key.
  const columns = useMemo(() => buildCatalogColumns(t), [t]);

  const query = useMemo(
    () => ({
      q: debouncedQ || undefined,
      facets: selections,
      ...sortToParams(sorting, columns),
      pageSize: CATALOG_PAGE_SIZE,
    }),
    [debouncedQ, selections, sorting, columns]
  );
  const {
    data,
    dataUpdatedAt,
    isLoading,
    isFetchingNextPage,
    hasNextPage,
    isError,
    fetchNextPage,
    refetch,
  } = useCatalogList(query);

  // The last page's summary is the current one: facet counts and totals are
  // computed for the query, not for the page.
  const pages = data?.pages ?? [];
  const summary = pages.length > 0 ? pages[pages.length - 1].summary : undefined;
  const degraded = summary?.degraded ?? false;

  // The presentational deprecated-last demotion only applies under the default
  // order: once the user has asked for a specific column sort, reordering the
  // page against it would make the header indicator a lie. A degraded listing
  // counts as default — the server ignored whatever sort state is lingering,
  // and demotion was always applied to the fallback's identifier order.
  // An empty sort state IS the default now, so this is simply "no column sorted".
  // A degraded listing counts as default too — the server ignored whatever sort
  // state is lingering, and demotion was always applied to the fallback's order.
  const isDefaultSort = degraded || sorting.length === 0;

  const rows = useMemo(
    () => {
      const items = (data?.pages ?? []).flatMap((page) => page.items);
      return isDefaultSort ? rankDeprecatedLast(items) : items;
    },
    // `dataUpdatedAt` is here on purpose: React Query's structural sharing can
    // preserve `data`'s identity across a same-key refetch whose contents changed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [data, dataUpdatedAt, isDefaultSort]
  );

  const server = useMemo<ServerAdapter<CatalogEntry>>(
    () => ({
      rows,
      isLoading,
      isFetchingNextPage,
      hasMore: hasNextPage,
      isError,
      fetchNextPage: () => void fetchNextPage(),
      refetch: () => void refetch(),
    }),
    [rows, isLoading, isFetchingNextPage, hasNextPage, isError, fetchNextPage, refetch]
  );

  const openEntry = (entry: CatalogEntry) => {
    // An internal (platform) template has no detail plane: routed as a package, it opened
    // to "That entry could not be opened". The update chip treats it the same way.
    if (entry.docType === 'internal_template') return;
    navigate({
      to: '/workflows/templates/$entryId' as string,
      params: { entryId: entryId(entry) } as Record<string, string>,
      // The row already knows which plane it is; carrying it in the URL saves the
      // detail page from probing one endpoint and falling back to the other.
      search: { plane: entry.docType === 'resource' ? 'resource' : 'package' } as Record<
        string,
        string
      >,
    });
  };

  const hasQuery = debouncedQ.length > 0;
  const hasFilters = Object.keys(selections).length > 0;
  const isNarrowed = hasQuery || hasFilters;

  /**
   * How a facet VALUE is worded, shared by the dropdown options and the chips.
   *
   * One function because these are two renderings of the same fact: a dropdown
   * offering "Package" beside a chip reading "Content type: package" would be one
   * selection described two ways, and the chip is what a user reads to work out
   * which control to go and fix.
   */
  const facetValueLabel = useCallback(
    (axis: FacetAxis, value: string) =>
      axis === 'content_type'
        ? t(`templates:CATALOG.DOC_TYPE.${toKeySegment(value)}`, { defaultValue: value })
        : value,
    [t]
  );

  /**
   * The facet axes offered in the filter bar, as shared-component input.
   *
   * Counts ride along on each option and are the server's verbatim. That
   * matters specifically because the server excludes a group's own selections from
   * its counts, so an unpicked value shows what adding it would yield — recomputing
   * from the loaded page would reproduce the bug the backend fixed.
   *
   * Built by walking `FILTER_BAR_AXES` and looking each axis up, rather than
   * filtering the response: that fixes the field order to the declared one, and an
   * axis the server did not return simply does not render.
   */
  const facetFields = useMemo(() => {
    const groups = new Map((summary?.facets ?? []).map((group) => [group.axis, group]));
    return FILTER_BAR_AXES.flatMap((axis) => {
      const group = groups.get(axis);
      // No values means nothing to choose from — an empty dropdown reads as a
      // catalog with nothing in it.
      if (!group || group.values.length === 0) return [];
      return [
        {
          axis,
          label: t(`templates:FACETS.AXIS.${toKeySegment(axis)}`, { defaultValue: axis }),
          options: group.values.map((facet) => ({
            value: facet.value,
            label: facetValueLabel(axis, facet.value),
            count: facet.count,
          })),
        },
      ];
    });
  }, [summary?.facets, t, facetValueLabel]);

  /**
   * One chip per selected value, labelled with its axis.
   *
   * `"Integration: slack"`, never `"slack"` — the shared component requires the
   * axis in the label because a bare value is ambiguous once two axes are active,
   * and it is the axis that tells you which control to go and fix.
   */
  const appliedChips = useMemo<AppliedFilterChip[]>(
    () =>
      (Object.entries(selections) as [FacetAxis, string[] | undefined][]).flatMap(
        ([axis, values]) => {
          const axisLabel = t(`templates:FACETS.AXIS.${toKeySegment(axis)}`, {
            defaultValue: axis,
          });
          return (values ?? []).map((value) => ({
            id: `${axis}:${value}`,
            label: `${axisLabel}: ${facetValueLabel(axis, value)}`,
            onRemove: () => toggleApplied(axis, value),
          }));
        }
      ),
    [selections, toggleApplied, t, facetValueLabel]
  );

  // Handed to `DataGridToolbar`'s `status` slot — the standard home for a live
  // status or count beside the filters, which is where the executions grid puts
  // its live-status indicator. It was briefly trailing content on the chips row,
  // which put it somewhere no other grid keeps it.
  const countLine = (
    <CountLine
      shown={rows.length}
      total={summary?.total}
      unfilteredTotal={summary?.unfilteredTotal}
      narrowed={isNarrowed}
    />
  );

  const emptyState = (
    <CatalogEmptyState
      // Two genuinely different situations: nothing published to this tenant
      // versus a filter set that excludes everything. The second one gets exits.
      variant={isNarrowed ? 'zero-results' : 'no-content'}
      onClearQuery={hasQuery ? () => setSearch('') : undefined}
      onClearFilters={hasFilters ? clearApplied : undefined}
    />
  );

  const controller = useDataGrid<CatalogEntry>({
    gridId: 'templates-catalog',
    columns,
    getRowId: (entry) => `${entry.docType}:${entryId(entry)}`,
    server,
    // Inline column sorting, the models-page pattern: in server mode the grid
    // never reorders locally — it reports the new state and the query refetches
    // with the mapped `sort`/`order`. Withdrawn in degraded mode, where
    // the fallback orders by identifier and says so; offering headers that
    // request a sort the server will ignore would be a lie.
    //
    // `reordering` implies `columnVisibility`, which is how the column manager
    // becomes reachable — nine columns with no way to hide any was this grid's
    // largest divergence from its siblings.
    features: { sorting: !degraded, reordering: true },
    initialSorting: DEFAULT_SORTING,
    onSortingChange: setSorting,
    // The only way to open an entry, now that the row-action menu is gone. Not a
    // mouse-only affordance: the grid gives the body `tabIndex={0}`, moves a
    // keyboard cursor with the arrow keys, and activates the cursored row on Enter
    // or Space — so the menu was a second route to the same place, on every row,
    // costing a column of width to hold one item.
    onRowClick: openEntry,
    // Region-restricted rows stay clickable: `onRowClick` is unconditional, and
    // nothing here disables a row.
    stateRenderers: { empty: emptyState },
    initialColumnVisibility: CATALOG_INITIAL_COLUMN_VISIBILITY,
    persistViewState: true,
    // Virtualized from the first row rather than after a threshold, matching the
    // other list surfaces: crossing a threshold swaps the scroll container
    // mid-session, which moves the list under whoever is reading it.
    // `infiniteScroll` then pages off the rendered range, so the cursor advances
    // without anyone hunting for a "Load more" button.
    virtualizationThreshold: 0,
    infiniteScroll: true,
    rowEstimate: CATALOG_ROW_ESTIMATE,
    'aria-label': t('templates:CATALOG.TABLE_CAPTION'),
  });

  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className="space-y-6 p-6"
    >
      <PageHeader
        title={t('templates:CATALOG.TITLE')}
        description={t('templates:CATALOG.DESCRIPTION')}
        // No `count` slot: this page already reports counts the server computed —
        // matched total AND unfiltered total — which `CountLine` renders next to
        // the search box. `PageHeader`'s count is loaded-rows + hasMore, a weaker
        // answer, and two count surfaces disagreeing is worse than one good one.
      />

      {/* Catalog | Imports — one page, two addresses. The selection is
          the URL's, so a shared link opens the same half. */}
      <Tabs
        selectedKey={view}
        onSelectionChange={(key) => onViewChange?.(key as TemplatesView)}
        aria-label={t('templates:VIEWS.LABEL')}
      >
        <TabList>
          <Tab id="catalog">{t('templates:VIEWS.CATALOG')}</Tab>
          <Tab id="installed">{t('templates:VIEWS.INSTALLED')}</Tab>
          <Tab id="imports" data-onboarding="templates-imports-tab">
            {t('templates:VIEWS.IMPORTS')}
          </Tab>
        </TabList>
      </Tabs>

      {view === 'imports' && <ImportsView />}
      {view === 'installed' && <InstallationsView />}

      {view === 'catalog' && (
        <>
          {summary && <DegradedBanner summary={summary} />}

          {/* Discovery above, comprehensive lookup below. The rail owns its own
              query and withdraws itself when degraded — see its module doc. */}
          <FeaturedPackagesRail browseAllHref={`#${GRID_ANCHOR_ID}`} />

          {/* The grid block, in the shape every other list surface uses: a toolbar
              carrying the filters, the applied chips, then the table inside a card.
              The filter fields are withdrawn in degraded mode, where there are no
              counts to put in the dropdowns and empty ones read as an empty
              catalog — the banner above names the withdrawal. */}
          <div className="space-y-4" id={GRID_ANCHOR_ID} data-onboarding="templates-catalog">
            <DataGridToolbar controller={controller} status={countLine}>
              <FilterBar>
                <FilterField label={t('templates:CATALOG.SEARCH_LABEL')} width="grow">
                  <Input
                    aria-label={t('templates:CATALOG.SEARCH_LABEL')}
                    placeholder={t('templates:CATALOG.SEARCH_PLACEHOLDER')}
                    value={search}
                    // RAC hands the value straight through, not a DOM event.
                    onChange={setSearch}
                    // Free-text search is withdrawn in degraded mode.
                    isDisabled={degraded}
                  />
                </FilterField>

                {!degraded &&
                  facetFields.map((field) => (
                    <FilterField key={field.axis} label={field.label}>
                      <FilterMultiSelect
                        presentation="field"
                        label={field.label}
                        // No `emptyValueLabel`: the shared fallback is
                        // `FILTERS.ANY`, and the field is already captioned with
                        // the axis, so the summary reads "Integration / Any"
                        // without a per-axis phrase to translate and keep in step.
                        options={field.options}
                        value={selections[field.axis] ?? []}
                        onChange={(values) => setAppliedAxis(field.axis, values)}
                      />
                    </FilterField>
                  ))}
              </FilterBar>
            </DataGridToolbar>

            {/* Chips are the only place the applied set is legible without opening
                every dropdown — a trigger reports HOW MANY values an axis has, not
                which. */}
            <AppliedFilterChips chips={appliedChips} onClearAll={clearApplied} />

            <Surface variant="card">
              {/* The virtual scroller defaults to 32rem, which is a small window on
                  a full-page list. Give it most of the viewport instead. */}
              <div style={{ ['--dg-virtual-max-height' as string]: 'min(72vh, 64rem)' }}>
                <DataGrid controller={controller} showToolbar={false} />
              </div>
            </Surface>
          </div>
        </>
      )}
    </motion.div>
  );
}

interface CountLineProps {
  shown: number;
  total?: number;
  unfilteredTotal?: number;
  narrowed: boolean;
}

/**
 * "8 of 8" plus "Filtered from 12" when the listing is narrowed.
 *
 * Both totals are server-derived. When the server withholds them — the degraded
 * path withdraws `total_count` — the line reports only what is on screen rather
 * than presenting a page length as a total.
 */
function CountLine({ shown, total, unfilteredTotal, narrowed }: CountLineProps) {
  const { t } = useI18n('templates');
  const showFilteredFrom =
    narrowed && typeof unfilteredTotal === 'number' && unfilteredTotal !== total;

  return (
    <p className="text-text-secondary pb-2 text-xs tabular-nums" data-testid="catalog-count">
      {typeof total === 'number'
        ? t('templates:CATALOG.COUNT', { shown, total })
        : t('templates:CATALOG.COUNT_SHOWN_ONLY', { shown })}
      {showFilteredFrom ? (
        <span className="ml-2">
          {t('templates:CATALOG.FILTERED_FROM', { total: unfilteredTotal })}
        </span>
      ) : null}
    </p>
  );
}
