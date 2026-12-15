/**
 * ExecutionList — pipeline executions on the shared data-grid (server mode).
 *
 * Cursor "load more" via `useExecutionsInfinite` + `useInfiniteListAdapter`.
 * Search + status stay consumer-owned fetch controls in the toolbar; sorting is
 * translated to the backend's `sort_by`/`sort_order` params by the grid's shared
 * `serverSortParams`, so a sort refetches from the server rather than reordering
 * only the loaded window.
 *
 * Which columns are sortable is declared by `meta.sortField` in
 * `execution-columns.tsx` — not here, and not in a lookup map.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearch } from '@tanstack/react-router';
import type { SortingState } from '@tanstack/react-table';
import { Surface, Input, Dialog, Switch, Button, toast } from '@/shared/components/ui/primitives';
import {
  AppliedFilterChips,
  CUSTOM_RANGE_ID,
  DateRangeFilter,
  FilterBar,
  FilterCheckboxList,
  FilterField,
  FilterGroupPopover,
  FilterGroupSection,
  FilterMultiSelect,
  isDateRangeActive,
  resolveDateRange,
  type AppliedFilterChip,
  type CustomDateRange,
  type DateRangePreset,
  type FilterOption,
} from '@/shared/components/filters';
import { useI18n } from '@/i18n';
import { usePipelinePermissions } from '@/authorization/hooks/usePipelinePermissions';
import { Activity, RefreshCw, SearchX, WifiOff, XCircle } from 'lucide-react';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import {
  DataGrid,
  DataGridToolbar,
  serverSortParams,
  useDataGrid,
  useInfiniteListAdapter,
} from '@/shared/components/ui/data-grid';
import {
  useExecutionsInfinite,
  useBatchRetryExecutions,
  useExecutionFacets,
} from '../api/executions';
import { EXECUTIONS_STALE_TIME_MS } from '../api/executions';
import type { ExecutionFacet, ExecutionFilters } from '../api/executions';
import { bulkPreflight } from './redriveDialogModel';
import { useExecutionWebSocket } from '../hooks/useExecutionWebSocket';
import { buildExecutionColumns, EXECUTION_TIEBREAK_COLUMN } from './execution-columns';
import { ExecutionDetail } from './ExecutionDetail';
import { RedriveDialog } from './RedriveDialog';
import { formatTriggerSource } from './triggerSourceLabel';
import { AbortDialog } from './AbortDialog';
import type { Execution, ExecutionStatus } from '../types';

/** Terminal statuses are re-drivable; only `running` is abortable. */
const TERMINAL_STATUSES: ExecutionStatus[] = ['succeeded', 'failed', 'timed_out', 'aborted'];

// Filter options

/**
 * Statuses the list can filter by, as a MULTI-select.
 *
 * The API ORs comma-separated values (`{"terms": {"status": [...]}}`), and the
 * dashboard's workflow-status widget already sends them that way. This page used a
 * single-select, which made the actual triage question — "show me failed AND
 * timed_out" — unreachable against a contract that supported it all along.
 */
const STATUS_VALUES: ExecutionStatus[] = ['running', 'succeeded', 'failed', 'timed_out', 'aborted'];

/**
 * Relative windows offered in place of two bare date inputs, plus Custom.
 *
 * Relative first because it is the question an operator actually has ("what broke in
 * the last hour"), and because it has no timezone to get wrong — the date inputs this
 * replaced were widened to UTC day boundaries, so a reader in UTC-5 asking for
 * "today" silently got a window shifted five hours. Custom covers what presets cannot
 * ("during the incident on the 14th") and uses `datetime-local`, so it is read in the
 * user's own clock and converted to UTC for the wire.
 *
 * `null` hours means "no bound" — the unfiltered hot window.
 */
const RANGE_PRESETS: readonly DateRangePreset[] = [
  { id: 'all', hours: null },
  { id: '1h', hours: 1 },
  { id: '24h', hours: 24 },
  { id: '7d', hours: 24 * 7 },
  { id: '30d', hours: 24 * 30 },
];

const DEFAULT_RANGE = 'all';

/** What the list keeps in the address, so a filtered view can be shared or reloaded. */
interface ExecutionsUrlState {
  executionId?: string;
  step?: string;
  tab?: string;
  fanOutGroupId?: string;
  q?: string;
  status?: string;
  pipelines?: string;
  trigger?: string;
  environment?: string;
  range?: string;
  test?: boolean;
}

/** A comma-separated URL value as a list; an absent or empty value is no selection. */
function splitParam(value: string | undefined): string[] {
  return (value ?? '')
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean);
}

/** The reverse: no selection leaves the parameter out of the address entirely. */
function joinParam(values: string[]): string | undefined {
  return values.length > 0 ? values.join(',') : undefined;
}

/**
 * Turn a server facet into popover options, unioned with whatever is selected.
 *
 * ORDER COMES FROM THE SERVER and is preserved here, not re-sorted: a terms
 * aggregation returns buckets by descending count, so the pipelines that ran most
 * often sort to the top of the list. That is a change from the alphabetical order the
 * row-derived version produced, and it is the better default for a list whose long tail
 * is reachable through the search box — the values most likely to be wanted are the ones
 * you can see without typing.
 *
 * The union is not belt-and-braces. The server computes each axis as if its own
 * selection were not applied, which keeps siblings visible — but a selected value whose
 * count under the OTHER filters is zero has no bucket at all, so without this it would
 * vanish from its own option list while still narrowing the table: a filter that is
 * applied, visible as a chip, and impossible to untick from the control that set it.
 *
 * A selected-but-unlisted value gets no count rather than a zero. Zero is a claim
 * ("this matches nothing"), and here the truth is that the server did not say.
 */
function toOptions(facet: ExecutionFacet | undefined, selected: string[]): FilterOption[] {
  const options: FilterOption[] = (facet?.values ?? []).map(({ value, count, label }) => ({
    value,
    count,
    ...(label ? { label } : {}),
  }));
  const listed = new Set(options.map((option) => option.value));
  for (const value of selected) {
    if (!listed.has(value)) options.push({ value });
  }
  return options;
}

/** The label a facet gave a value, for chips — falls back to the raw value. */
function facetLabel(facet: ExecutionFacet | undefined, value: string): string {
  return facet?.values.find((entry) => entry.value === value)?.label ?? value;
}

/**
 * The order the list opens in — and the order the API applies when it gets no
 * sort params at all (`start_time desc`).
 *
 * Seeding this rather than starting empty is what makes the header tell the truth:
 * with `[]` the grid reported `aria-sort="none"` on every column while the rows
 * were in fact newest-first, so a reader could not tell what order they were
 * looking at and the first click on "Started" jumped to ASCENDING — away from the
 * order already on screen. It is also the grid's `secondarySort` column, so ties
 * under any other sort fall back to this same "most recent first" reading.
 */
const DEFAULT_SORTING: SortingState = [{ id: EXECUTION_TIEBREAK_COLUMN, desc: true }];

/**
 * Rows fetched per cursor page.
 *
 * Deliberately larger than one screenful so the virtualizer's prefetch window sits
 * INSIDE a page rather than past its end — otherwise the first page triggers the
 * second immediately and every screen costs two requests.
 *
 * Note it equals `MAX_BULK`: select-all on a freshly loaded page selects exactly the
 * most a bulk re-drive will accept, so the cap is reachable but never silently
 * exceeded by a single page.
 */
const EXECUTIONS_PAGE_SIZE = 100;

/**
 * Row height at dense density, for the virtualizer's initial estimate.
 *
 * 45px, DERIVED — not measured on this list, because the environment available for
 * measurement has no executions to sample. It follows the two grids that WERE
 * measured (users and teams, both 45px at dense): a row is
 * `max(cell height) + 1px border`, and the tallest cell is the row-actions cell at
 * 44px — a 32px icon button inside `--dg-pad-y` 0.375rem top and bottom. Every
 * execution is either terminal or running, so exactly one row action is visible
 * and the kebab always renders. The StatusPill cell is ~35px, well under it.
 *
 * This supersedes an earlier 51px "measured across 174 rows" at comfortable
 * density, which cannot be reconciled with the 40px icon button of that time: a
 * 40px button inside 12px padding is a 64px cell, so those rows should have been
 * 65px. Something about that sample is unexplained, so it is not trusted here.
 * Re-measure once this list has rows again.
 *
 * Worth keeping in step with the column widths above: this only sizes UNRENDERED
 * rows, so at 100 rows a page an error compounds into thousands of pixels of
 * scrollbar drift.
 */
const EXECUTION_ROW_ESTIMATE = 45;

/**
 * Translate the grid's sort state into the executions endpoint's params.
 *
 * The column→field mapping and the null placement both come off `meta.sortField` /
 * `meta.sortNulls` in `execution-columns.tsx`; this only renames the resolved
 * selection to the wire params. An unresolvable sort sends nothing and lets the
 * API apply its documented `start_time desc` default.
 */
function sortToParams(
  sorting: SortingState,
  columns: ReturnType<typeof buildExecutionColumns>
): Pick<
  ExecutionFilters,
  'sort_by' | 'sort_order' | 'sort_nulls' | 'secondary_sort_by' | 'secondary_sort_order'
> {
  const sort = serverSortParams(sorting, columns, {
    secondarySort: { columnId: EXECUTION_TIEBREAK_COLUMN },
  });
  if (!sort) return {};
  return {
    sort_by: sort.field,
    sort_order: sort.order,
    ...(sort.nulls ? { sort_nulls: sort.nulls } : {}),
    ...(sort.secondary
      ? {
          secondary_sort_by: sort.secondary.field,
          secondary_sort_order: sort.secondary.order,
        }
      : {}),
  };
}

// Component

export function ExecutionList() {
  const { t } = useI18n(['workflows', 'common']);
  // The address the page opened with. Read ONCE: after that the controls own the
  // state and the address mirrors them (see the sync effect below), so a filtered
  // view — or the run that is open — survives a reload and can be sent as a link.
  const urlSearch = useSearch({ strict: false }) as ExecutionsUrlState;
  const [opened] = useState<ExecutionsUrlState>(() => urlSearch);
  const [search, setSearch] = useState(opened.q ?? '');
  const [statusFilter, setStatusFilter] = useState<string[]>(() =>
    splitParam(opened.status)
      .map((value) => value.toLowerCase())
      .filter((value) => (STATUS_VALUES as string[]).includes(value))
  );
  const [sorting, setSorting] = useState<SortingState>(DEFAULT_SORTING);
  // Facets + test toggle. All of them live in the always-visible filter
  // row now: they used to sit behind a "More filters" disclosure, which meant a set
  // filter kept narrowing the list after the panel closed with nothing on screen
  // saying so — the collapsed trigger even highlighted when the panel was OPEN,
  // which is the inverse of the signal a hidden filter needs.
  const [triggerFilter, setTriggerFilter] = useState<string[]>(() => splitParam(opened.trigger));
  const [environmentFilter, setEnvironmentFilter] = useState<string[]>(() =>
    splitParam(opened.environment)
  );
  // Which pipelines' runs to show. A MULTI-select on the main filter row rather than
  // inside "More": "compare these two pipelines" is a first-order triage question, and
  // the list already renders a Pipeline column so a mixed result set stays readable.
  // The values are pipeline LINEAGE ids. Seeded from `?pipelines=`, this page's own
  // mirror of the control, which is also what the canvas Runs dock's "Open in
  // Executions" links with.
  const [pipelineFilter, setPipelineFilter] = useState<string[]>(() =>
    splitParam(opened.pipelines)
  );
  const navigate = useNavigate();
  // `?fanOutGroupId=` (a Publish Event per Item step's output links here). It is the
  // subject of the page, not a seed for a filter the user then edits, and a shared
  // link must show the same group. The chip removes it.
  const fanOutGroupId = urlSearch.fanOutGroupId;
  const clearFanOutGroup = useCallback(() => {
    void navigate({
      to: '/workflows/executions',
      search: (prev) => ({ ...prev, fanOutGroupId: undefined }),
      replace: true,
    });
  }, [navigate]);
  const [range, setRange] = useState<string>(() =>
    RANGE_PRESETS.some((preset) => preset.id === opened.range)
      ? (opened.range as string)
      : DEFAULT_RANGE
  );
  const [customRange, setCustomRange] = useState<CustomDateRange>({});
  const [includeTest, setIncludeTest] = useState(opened.test === true);
  // Deep-link support: `?executionId=…` (e.g. from the dashboard workflow-status
  // widget) opens that execution's detail drawer on mount. `step` and `tab`
  // narrow it further — a shared link lands on the exact step and view the
  // sender was looking at, instead of leaving the recipient to hunt for it.
  const initialExecutionId = opened.executionId;
  const initialStepName = opened.step;
  const initialTab = opened.tab;
  // Clicking a row opens the execution detail in a right-side drawer.
  const [openExecutionId, setOpenExecutionId] = useState<string | null>(initialExecutionId ?? null);
  // Row-action targets for the re-drive / abort dialogs.
  const [redriveTarget, setRedriveTarget] = useState<Execution | null>(null);
  const [abortTarget, setAbortTarget] = useState<Execution | null>(null);

  const handleRowClick = useCallback((row: Execution) => {
    setOpenExecutionId(row.executionId);
  }, []);

  // Debounce the search box so typing doesn't fire a request per keystroke. The
  // delay is deployment config (`ui.debounceMs`), not a constant here — see
  // `useDebouncedValue`. Every other filter is a discrete selection, so it applies
  // immediately and needs no debounce.
  const debouncedSearch = useDebouncedValue(search);

  // Mirror the controls into the address. `replace`: changing a filter or opening
  // a run is not a page of history. The step/tab deep link is kept only while the
  // run it named is the one open — it belongs to that run and no other. A custom
  // date range is not mirrored (it is two timestamps, not a named choice).
  useEffect(() => {
    const keepDeepLink = openExecutionId !== null && openExecutionId === initialExecutionId;
    void navigate({
      to: '/workflows/executions',
      search: (prev) => ({
        ...prev,
        q: debouncedSearch || undefined,
        status: joinParam(statusFilter),
        pipelines: joinParam(pipelineFilter),
        trigger: joinParam(triggerFilter),
        environment: joinParam(environmentFilter),
        range: range !== DEFAULT_RANGE && range !== CUSTOM_RANGE_ID ? range : undefined,
        test: includeTest ? true : undefined,
        executionId: openExecutionId ?? undefined,
        step: keepDeepLink ? initialStepName : undefined,
        tab: keepDeepLink ? initialTab : undefined,
      }),
      replace: true,
    });
  }, [
    navigate,
    debouncedSearch,
    statusFilter,
    pipelineFilter,
    triggerFilter,
    environmentFilter,
    range,
    includeTest,
    openExecutionId,
    initialExecutionId,
    initialStepName,
    initialTab,
  ]);

  // Declared before `filters`: the sort→params translation reads `meta.sortField`
  // off these columns, so the column set is now an input to the query key.
  const columns = useMemo(() => buildExecutionColumns(t), [t]);

  // Absolute bounds for the selection, recomputed ONLY when the selection changes.
  // A relative preset resolves against `Date.now()`, so evaluating this inline would
  // put a moving value into the query key and refetch on every render.
  const rangeBounds = useMemo(
    () => resolveDateRange(RANGE_PRESETS, range, customRange, DEFAULT_RANGE),
    [range, customRange]
  );

  /**
   * Everything that changes WHICH runs match, with none of the sorting.
   *
   * Shared verbatim with the facets query, which is what makes the option lists
   * describe the rows on screen. Sorting is deliberately excluded: it reorders the
   * same result set, so folding it in here would refetch every option list on a header
   * click for identical counts.
   */
  const narrowingFilters = useMemo(
    () => ({
      ...(debouncedSearch ? { q: debouncedSearch } : {}),
      // Comma-joined because the API ORs the listed values.
      ...(statusFilter.length > 0 ? { status: statusFilter.join(',') } : {}),
      ...(pipelineFilter.length > 0 ? { pipeline: pipelineFilter.join(',') } : {}),
      ...(triggerFilter.length > 0 ? { trigger_source: triggerFilter.join(',') } : {}),
      ...(environmentFilter.length > 0 ? { environment: environmentFilter.join(',') } : {}),
      ...rangeBounds,
      ...(includeTest ? { include_test: true } : {}),
      ...(fanOutGroupId ? { fanOutGroupId } : {}),
    }),
    [
      debouncedSearch,
      statusFilter,
      pipelineFilter,
      triggerFilter,
      environmentFilter,
      rangeBounds,
      includeTest,
      fanOutGroupId,
    ]
  );

  const filters = useMemo(
    () => ({
      ...narrowingFilters,
      ...sortToParams(sorting, columns),
    }),
    [narrowingFilters, sorting, columns]
  );

  // Result props are TRACKED (React Query's default): the adapter reads `data`,
  // and structural sharing gives `data` a new identity exactly when page content
  // changed, so a live refetch repaints the rows it changed and an unchanged one
  // renders nothing. The earlier `notifyOnChangeProps: 'all'` re-rendered the
  // whole grid on every fetch start/end as well (measured: ~4 grid renders —
  // every cell — per live refetch).
  // 100 per page, not the factory's default 20. Two reasons, both consequences of
  // windowing from the first row: a 20-row page sat entirely inside the virtualizer's
  // PREFETCH_ROWS window, so the grid fired a second request before the user touched
  // anything — two round trips to fill one screen. And executions is a scanning
  // surface: people scroll it looking for a failure, so fewer, larger pages mean
  // fewer stalls mid-scroll. 100 matches what the other execution queries already
  // ask this endpoint for.
  const query = useExecutionsInfinite(filters, { pageSize: EXECUTIONS_PAGE_SIZE });
  const server = useInfiniteListAdapter<Execution>(query);

  /**
   * What is selectable on each axis, from an OpenSearch aggregation over the
   * executions themselves.
   *
   * This replaces deriving options from whichever rows had happened to load. That
   * stand-in could only ever offer what had scrolled past — so a pipeline that ran once
   * last week was undiscoverable — and carried no counts. Before it, these were
   * free-text boxes that required knowing the exact stored token.
   *
   * Sent the same narrowing filters as the list, so the options and the rows agree. The
   * server counts each axis as if its own selection were not applied, which is what
   * keeps a multi-select able to grow past its first value.
   *
   * Fetched on mount, in parallel with the first page of rows — NOT deferred until a
   * popover opens. Nothing renders a count before then, so deferring would save a
   * request, but it would spend the saving at the worst moment: the first open would
   * show an empty panel that is indistinguishable from an axis with genuinely no
   * values. The options need to be there before they are asked for.
   */
  const facetsQuery = useExecutionFacets(narrowingFilters);
  const facets = facetsQuery.data;

  /**
   * Refresh the option lists when a filter panel is opened, but only if they have gone
   * stale (60s — see `FACETS_STALE_TIME_MS`).
   *
   * This is the one moment a refresh is both wanted and harmless. It cannot happen on a
   * timer: the panel is open while the user is reading it, and re-counting there moves
   * options under the pointer. But without any trigger the options could not refresh at
   * all on an idle page — `refetchOnWindowFocus` is off globally and this query is not
   * polled, so a pipeline whose first run started after page load would be missing from
   * the list with no way for the user to make it appear. Opening the panel is the moment
   * the list has to be right, and the cached options render immediately while the
   * refetch lands behind them.
   *
   * Gated on `isStale` rather than refetching unconditionally, so repeatedly opening a
   * popover does not cost an aggregation per open.
   */
  const refreshFacetsIfStale = useCallback(() => {
    if (facetsQuery.isStale) void facetsQuery.refetch();
    // `isStale` and `refetch` are the only inputs; both come off the query result.
  }, [facetsQuery]);

  const statusOptions = useMemo(
    () =>
      STATUS_VALUES.map((value) => ({
        value,
        label: t(`PIPELINES.EXECUTIONS.STATUS.${value.toUpperCase()}`),
        // Counts come from the facet, but the OPTIONS stay this fixed list: status is a
        // closed set of five, so all five should always be offerable. Driving the
        // options off the facet would hide `aborted` until something had been aborted —
        // exactly when someone wants to check whether anything was.
        //
        // A status with no bucket counts ZERO rather than "unknown", and only here: the
        // set is closed and five values cannot hit the server's bucket cap, so the
        // aggregation is complete and a missing bucket genuinely means none. Until the
        // facet loads there is no count at all, because then we really do not know.
        ...(facets?.status
          ? {
              count: facets.status.values.find((entry) => entry.value === value)?.count ?? 0,
            }
          : {}),
      })),
    [t, facets]
  );
  // Options for the open-ended axes come from the facet, unioned with the current
  // selection — see `toOptions` for why the union is load-bearing.
  //
  // The pipeline axis is the pipeline LINEAGE, not the pipeline id: the server groups
  // runs by it, so a default pipeline that was installed again is still one option.
  const pipelineOptions = useMemo(
    () => toOptions(facets?.pipeline, pipelineFilter),
    [facets, pipelineFilter]
  );
  // Labelled the way the Trigger column reads ("Connectors — Object ingested"),
  // not by the stored token: the filter and the column name the same thing.
  const triggerOptions = useMemo(
    () =>
      toOptions(facets?.trigger_source, triggerFilter).map((option) => ({
        ...option,
        label: option.label ?? (formatTriggerSource(option.value).label || option.value),
      })),
    [facets, triggerFilter]
  );
  const environmentOptions = useMemo(
    () => toOptions(facets?.environment, environmentFilter),
    [facets, environmentFilter]
  );

  /**
   * One chip per active filter, each worded with its axis.
   *
   * Search is deliberately NOT a chip: it has a visible input holding the value, so
   * a chip would be a second place to clear the same thing. Everything whose control
   * only shows a count gets one.
   */
  const appliedChips = useMemo(() => {
    const chips: AppliedFilterChip[] = [];
    const axis = (labelKey: string, value: string, label: string, remove: () => void) => ({
      id: `${labelKey}:${value}`,
      label: `${t(labelKey)}: ${label}`,
      onRemove: remove,
    });
    for (const value of statusFilter) {
      chips.push(
        axis(
          'PIPELINES.FILTERS.STATUS_LABEL',
          value,
          t(`PIPELINES.EXECUTIONS.STATUS.${value.toUpperCase()}`),
          () => setStatusFilter((prev) => prev.filter((v) => v !== value))
        )
      );
    }
    for (const value of pipelineFilter) {
      chips.push(
        // Named by the pipeline, not by its lineage id: the id is what filters, but a
        // chip is for reading. An unknown value falls back to the id rather than blank.
        axis(
          'PIPELINES.EXECUTIONS.TABLE.PIPELINE',
          value,
          facetLabel(facets?.pipeline, value),
          () => setPipelineFilter((prev) => prev.filter((v) => v !== value))
        )
      );
    }
    if (fanOutGroupId) {
      chips.push(
        axis(
          'PIPELINES.FILTERS.FAN_OUT_GROUP_LABEL',
          fanOutGroupId,
          fanOutGroupId,
          clearFanOutGroup
        )
      );
    }
    for (const value of triggerFilter) {
      chips.push(
        axis(
          'PIPELINES.FILTERS.TRIGGER_LABEL',
          value,
          formatTriggerSource(value).label || value,
          () => setTriggerFilter((prev) => prev.filter((v) => v !== value))
        )
      );
    }
    for (const value of environmentFilter) {
      chips.push(
        axis('PIPELINES.FILTERS.ENVIRONMENT_LABEL', value, value, () =>
          setEnvironmentFilter((prev) => prev.filter((v) => v !== value))
        )
      );
    }
    if (isDateRangeActive(range, customRange, DEFAULT_RANGE)) {
      chips.push(
        axis(
          'PIPELINES.EXECUTIONS.FILTERS.RANGE_LABEL',
          range,
          range === CUSTOM_RANGE_ID
            ? t('PIPELINES.EXECUTIONS.FILTERS.RANGE.CUSTOM')
            : t(`PIPELINES.EXECUTIONS.FILTERS.RANGE.${range.toUpperCase()}`),
          () => {
            setRange(DEFAULT_RANGE);
            setCustomRange({});
          }
        )
      );
    }
    // Scope, not a filter — but it still gets a chip, because it changes which runs
    // exist for this view and it now lives inside a grouped popover. Anything that
    // alters the result set from behind a closed control has to say so out here.
    if (includeTest) {
      chips.push({
        id: 'include_test',
        label: t('PIPELINES.EXECUTIONS.FILTERS.INCLUDING_TEST'),
        onRemove: () => setIncludeTest(false),
      });
    }
    return chips;
  }, [
    statusFilter,
    pipelineFilter,
    triggerFilter,
    environmentFilter,
    range,
    customRange,
    includeTest,
    fanOutGroupId,
    clearFanOutGroup,
    facets,
    t,
  ]);

  /**
   * Selections held behind the grouped "More" trigger.
   *
   * MUST count everything inside it. An undercount is precisely how a grouped filter
   * goes invisible: the badge is the only thing on a closed control that says it is
   * narrowing the list.
   */
  const moreActiveCount = triggerFilter.length + environmentFilter.length + (includeTest ? 1 : 0);

  /**
   * Reset EVERY filter, including the search box.
   *
   * The control this replaces cleared five of seven — it left search and status
   * alone and lived inside the collapsed panel, so the two it skipped were both
   * invisible and unreachable from it.
   */
  const clearAllFilters = useCallback(() => {
    setSearch('');
    setStatusFilter([]);
    setPipelineFilter([]);
    setTriggerFilter([]);
    setEnvironmentFilter([]);
    setRange(DEFAULT_RANGE);
    setCustomRange({});
    setIncludeTest(false);
  }, []);

  // Live updates: subscribe to the tenant-wide executions channel over the
  // shared realtime WebSocket; incoming events invalidate the list query so
  // new/updated runs appear without a manual refresh (degrades to refetch).
  const live = useExecutionWebSocket();

  // Poll fallback while the socket isn't live (paused/reconnecting) so the hub
  // still updates — the resilience contract (never block on the socket).
  //
  // Paced to the cache's own staleness window rather than a faster hand-picked
  // interval: `refetch()` on an infinite query refetches EVERY loaded page, so a 5s
  // tick against a 15s `staleTime` spent most of its work re-fetching rows the cache
  // still considered fresh. That was affordable at 20 rows a page; at 100 with
  // auto-paging it is hundreds of rows every few seconds.
  const refetch = query.refetch;
  useEffect(() => {
    if (!live.refetching) return;
    const id = setInterval(() => void refetch(), EXECUTIONS_STALE_TIME_MS);
    return () => clearInterval(id);
  }, [live.refetching, refetch]);

  // `reordering` surfaces the column manager; `selection: multiple` enables the
  // bulk re-drive flow.
  //
  // NO row expansion. The expanded body showed the involved assets, but its
  // input asset was an opaque UID rather than the object name, and its
  // "registered in catalog" line was never populated — so the disclosure arrow
  // on every row bought a panel that told the user nothing they could act on.
  // The same assets are shown, with their chips resolved, in the execution
  // detail panel that a row click opens (InvolvedAssets there is unchanged).
  const features = useMemo(
    () => ({ sorting: true, reordering: true, selection: 'multiple' as const }),
    []
  );

  // Bulk re-drive: map the selected ids to loaded executions, pre-flight
  // eligibility (terminal-only + 100 cap), fire the batch endpoint, and report
  // the per-run outcome. `server.rows` holds every loaded row.
  const batchRetry = useBatchRetryExecutions();
  const rowsById = useMemo(() => {
    const m = new Map<string, Execution>();
    for (const r of server.rows) m.set(r.executionId, r);
    return m;
  }, [server.rows]);

  const handleBulkRedrive = useCallback(
    async (ids: Array<string | number>) => {
      const selected = ids
        .map((id) => rowsById.get(String(id)))
        .filter((e): e is Execution => Boolean(e));
      const { eligible } = bulkPreflight(selected);
      if (eligible.length === 0) {
        toast.error(t('PIPELINES.EXECUTIONS.REDRIVE.SKIP_NOT_TERMINAL'));
        return;
      }
      try {
        const res = await batchRetry.mutateAsync(eligible.map((e) => e.executionId));
        toast.success(
          t('PIPELINES.EXECUTIONS.REDRIVE.BULK_RESULT', {
            succeeded: res.succeeded,
            total: res.total,
            skipped: res.skipped,
            failed: res.failed,
          })
        );
      } catch {
        toast.error(t('PIPELINES.EXECUTIONS.REDRIVE.BULK_ERROR'));
      }
    },
    [rowsById, batchRetry, t]
  );

  const bulkActions = useMemo(
    () => [
      {
        id: 'bulk-redrive',
        label: t('PIPELINES.EXECUTIONS.REDRIVE.BULK_ACTION'),
        icon: <RefreshCw size={15} aria-hidden="true" />,
        onAction: handleBulkRedrive,
      },
    ],
    [t, handleBulkRedrive]
  );
  // Whether anything is narrowing the list. Search counts although it has no chip:
  // an empty result under a search is "nothing matches", not "nothing has run".
  const isNarrowed = appliedChips.length > 0 || debouncedSearch.length > 0;
  const stateRenderers = useMemo(
    () => ({
      empty: isNarrowed ? (
        // Runs exist, the filters hide them. The "no executions yet" copy here told
        // a user with thousands of runs that none had ever started.
        <div
          className="flex flex-col items-center justify-center px-4 py-12"
          data-testid="executions-no-match"
        >
          <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-full bg-primary/10">
            <SearchX className="h-6 w-6 text-primary" aria-hidden="true" />
          </div>
          <h3 className="mb-1 text-base font-semibold text-text">
            {t('PIPELINES.EXECUTIONS.NO_MATCH.TITLE')}
          </h3>
          <p className="mb-3 max-w-md text-center text-sm text-text-secondary">
            {t('PIPELINES.EXECUTIONS.NO_MATCH.DESCRIPTION')}
          </p>
          <Button size="sm" variant="outline" onPress={clearAllFilters}>
            {t('PIPELINES.EXECUTIONS.NO_MATCH.CLEAR')}
          </Button>
        </div>
      ) : (
        <div className="flex flex-col items-center justify-center py-12 px-4">
          <div className="w-12 h-12 rounded-full bg-primary/10 flex items-center justify-center mb-3">
            <Activity className="w-6 h-6 text-primary" />
          </div>
          <h3 className="text-base font-semibold text-text mb-1">
            {t('PIPELINES.EXECUTIONS.EMPTY.TITLE')}
          </h3>
          <p className="text-text-secondary text-sm text-center max-w-md">
            {t('PIPELINES.EXECUTIONS.EMPTY.DESCRIPTION')}
          </p>
        </div>
      ),
    }),
    [t, isNarrowed, clearAllFilters]
  );

  // Row actions: Re-drive on terminal runs, Abort on running runs. The
  // dialogs enforce the finer eligibility (resume window etc.); here we just
  // show the right action for the row's status. Both are
  // `pipelines:execute` on the API, so a Viewer (read-only) is not offered an
  // action the server would answer with 403.
  const { canExecute } = usePipelinePermissions();
  const rowActions = useMemo(
    () => [
      {
        id: 'redrive',
        label: t('PIPELINES.EXECUTIONS.ROW_ACTIONS.REDRIVE'),
        icon: <RefreshCw size={15} aria-hidden="true" />,
        isHidden: (row: Execution) => !canExecute || !TERMINAL_STATUSES.includes(row.status),
        onAction: (row: Execution) => setRedriveTarget(row),
      },
      {
        id: 'abort',
        label: t('PIPELINES.EXECUTIONS.ROW_ACTIONS.ABORT'),
        icon: <XCircle size={15} aria-hidden="true" />,
        variant: 'danger' as const,
        isHidden: (row: Execution) => !canExecute || row.status !== 'running',
        onAction: (row: Execution) => setAbortTarget(row),
      },
    ],
    [t, canExecute]
  );

  const grid = useDataGrid<Execution>({
    gridId: 'pipelines.executions',
    columns,
    getRowId: (r) => r.executionId,
    server,
    onSortingChange: setSorting,
    // Seed the grid's own sort state to the same order the rows arrive in, so the
    // header's sort indicator (and `aria-sort`) matches reality on first paint.
    initialSorting: DEFAULT_SORTING,
    onRowClick: handleRowClick,
    rowActions,
    rowActionsVariant: 'menu',
    bulkActions,
    features,
    stateRenderers,
    // Execution ID is prefixed with the (identical) pipeline id, so it's noise
    // in the default view — hide it by default; users opt in via the column
    // manager. Persist their choice across reloads.
    // Ended and the bare asset count are hidden too: Started plus Duration already
    // say when a run ended, and the File column names the asset the count stood
    // for. Both stay one click away in the column manager.
    initialColumnVisibility: { executionId: false, endTime: false, assets: false },
    persistViewState: true,
    // Virtualized from the first row rather than after a threshold: switching
    // scroll containers mid-session (page scroll → inner scroller) moves the list
    // under the reader, and executions are unbounded so the switch would always
    // happen. `infiniteScroll` then pages off the rendered range, so nobody has to
    // find and press "Load more" — the button collapses to a focusable fallback for
    // keyboard users, since auto-loading depends on scrolling.
    virtualizationThreshold: 0,
    infiniteScroll: true,
    rowEstimate: EXECUTION_ROW_ESTIMATE,
    'aria-label': t('PIPELINES.EXECUTIONS.TITLE'),
  });

  // Drop the selection whenever the filters change.
  //
  // The grid clears selection itself on ITS own sort/filter changes — a documented
  // invariant, so a selection never references rows the user can no longer see. But
  // these filters are consumer-owned and bypass that path entirely, and this grid
  // has bulk re-drive: without this, selecting rows and then changing the status
  // filter leaves a selection pointing at rows that are no longer loaded, and the
  // bulk handler silently drops the unresolvable ids and reports them as
  // "not terminal" — the wrong explanation for "your selection is gone".
  useEffect(() => {
    // Say so when there was actually something to lose. A selection vanishing with
    // no explanation reads as a bug, and the user is mid-task — they picked rows for
    // a re-drive and then narrowed the list.
    if (grid.selection.count > 0) {
      toast.info(t('PIPELINES.EXECUTIONS.SELECTION_CLEARED'));
    }
    grid.selection.clear();
    // `grid.selection.clear` is stable; `filters` identity is the signal.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters]);

  /* Grid header content. Lives in the grid's own toolbar rather than in rows above
     it: filters, search and the column manager all answer "how am I looking at this
     table", and splitting them left the grid rendering a row whose only content was
     a right-aligned Columns button with dead space beside it.

     Row one is the controls, row two is the applied chips. Status and time stay on
     row one because they are what triage reaches for; the low-traffic axes (trigger,
     environment) and the test-run scope sit behind a single grouped trigger, which is
     what keeps the row from wrapping. Grouping is safe only because the trigger
     carries the summed active count and everything applied also appears as a chip:
     a filter is never both active and unannounced. */
  const filterBar = (
    <>
      <FilterBar>
        <FilterField label={t('PIPELINES.FILTERS.SEARCH_LABEL')} width="grow">
          <Input
            aria-label={t('PIPELINES.FILTERS.SEARCH_LABEL')}
            placeholder={t('PIPELINES.EXECUTIONS.FILTERS.SEARCH_PLACEHOLDER')}
            value={search}
            onChange={(v) => setSearch(v)}
          />
        </FilterField>
        <FilterField label={t('PIPELINES.EXECUTIONS.TABLE.PIPELINE')}>
          <FilterMultiSelect
            presentation="field"
            label={t('PIPELINES.EXECUTIONS.TABLE.PIPELINE')}
            emptyValueLabel={t('PIPELINES.EXECUTIONS.FILTERS.ALL_PIPELINES')}
            options={pipelineOptions}
            value={pipelineFilter}
            onChange={setPipelineFilter}
            onOpen={refreshFacetsIfStale}
            // The one axis whose value space is open-ended: a tenant has tens of
            // pipelines, so the list is offered with a search box (which the control
            // only renders once the list is long enough to scroll).
            searchable
            searchPlaceholder={t('PIPELINES.EXECUTIONS.FILTERS.SEARCH_PIPELINES')}
            emptyLabel={t('PIPELINES.EXECUTIONS.FILTERS.NO_FACET_VALUES')}
            // Say so when the server capped the list. Search only filters what came
            // back, so on a truncated axis a pipeline can be missing AND unfindable,
            // and silence there would read as "that pipeline has never run".
            hint={
              facets?.pipeline?.truncated
                ? t('PIPELINES.EXECUTIONS.FILTERS.TRUNCATED_FACET')
                : undefined
            }
          />
        </FilterField>
        <FilterField label={t('PIPELINES.FILTERS.STATUS_LABEL')}>
          <FilterMultiSelect
            presentation="field"
            label={t('PIPELINES.FILTERS.STATUS_LABEL')}
            emptyValueLabel={t('PIPELINES.FILTERS.ALL_STATUSES')}
            options={statusOptions}
            value={statusFilter}
            onChange={setStatusFilter}
          />
        </FilterField>
        <FilterField label={t('PIPELINES.EXECUTIONS.FILTERS.RANGE_LABEL')}>
          <DateRangeFilter
            presentation="field"
            label={t('PIPELINES.EXECUTIONS.FILTERS.RANGE_LABEL')}
            presets={RANGE_PRESETS}
            value={range}
            onChange={setRange}
            custom={customRange}
            onCustomChange={setCustomRange}
            unfilteredId={DEFAULT_RANGE}
            presetLabel={(id) => t(`PIPELINES.EXECUTIONS.FILTERS.RANGE.${id.toUpperCase()}`)}
            customLabel={t('PIPELINES.EXECUTIONS.FILTERS.RANGE.CUSTOM')}
          />
        </FilterField>
        <FilterField label={t('PIPELINES.EXECUTIONS.FILTERS.MORE')} width="sm">
          <FilterGroupPopover
            presentation="field"
            label={t('PIPELINES.EXECUTIONS.FILTERS.MORE')}
            activeCount={moreActiveCount}
            onOpen={refreshFacetsIfStale}
          >
            <FilterGroupSection>
              <FilterCheckboxList
                label={t('PIPELINES.FILTERS.TRIGGER_LABEL')}
                options={triggerOptions}
                value={triggerFilter}
                onChange={setTriggerFilter}
                emptyLabel={t('PIPELINES.EXECUTIONS.FILTERS.NO_FACET_VALUES')}
              />
            </FilterGroupSection>
            <FilterGroupSection>
              <FilterCheckboxList
                label={t('PIPELINES.FILTERS.ENVIRONMENT_LABEL')}
                options={environmentOptions}
                value={environmentFilter}
                onChange={setEnvironmentFilter}
                emptyLabel={t('PIPELINES.EXECUTIONS.FILTERS.NO_FACET_VALUES')}
              />
            </FilterGroupSection>
            <FilterGroupSection>
              {/* Scope, not a filter: it changes which runs exist for this view
                  rather than which of them are shown. Kept visually apart from the
                  axes above it for that reason. */}
              <Switch isSelected={includeTest} onChange={setIncludeTest}>
                {t('PIPELINES.FILTERS.SHOW_TEST')}
              </Switch>
            </FilterGroupSection>
          </FilterGroupPopover>
        </FilterField>
      </FilterBar>
    </>
  );

  /* Staleness only. The steady-state "connected" pill was removed: a permanently-green
     badge reports that nothing is wrong, which is the default assumption, so it cost a
     row of chrome to say nothing. This appears only when the socket has dropped and the
     list is on the poll fallback, i.e. when what you are reading may be behind.

     Out of the filter row and into the header's status slot, which is positioned out of
     flow: it comes and goes on the socket's schedule, and in the row it was widening a
     flex line, so its arrival nudged the controls sideways mid-use. */
  const liveStatus = (
    <span aria-live="polite">
      {live.showPausedIndicator && (
        <span
          className="text-wf-status-warning inline-flex items-center gap-1.5 text-xs"
          title={t('PIPELINES.EXECUTIONS.LIVE.PAUSED')}
        >
          <WifiOff size={13} aria-hidden="true" />
          {t('PIPELINES.EXECUTIONS.LIVE.PAUSED')}
        </span>
      )}
    </span>
  );

  return (
    <div className="space-y-4" data-onboarding="executions-list">
      {/* Above the card, not inside it: the header is page chrome, so it stays on the
          page background and the card still begins at the column headers. Rendered
          here rather than by `<DataGrid>` for that reason alone — the layout inside
          the row is identical either way. */}
      <DataGridToolbar controller={grid} status={liveStatus}>
        {filterBar}
      </DataGridToolbar>

      {/* What IS filtered, which the controls above cannot answer once a grouped
          popover is closed. Its own row rather than a second line inside the toolbar,
          so the grid's buttons stay on the control line instead of being pushed up
          beside the captions. Renders nothing when nothing is applied, so it costs no
          vertical space in the default state. */}
      <AppliedFilterChips chips={appliedChips} onClearAll={clearAllFilters} />

      {/* The virtual scroller defaults to 32rem, which is a small window on a
          full-page list. Give it most of the viewport instead, leaving room for the
          page heading and the filter row above it. */}
      <Surface variant="card">
        <div style={{ ['--dg-virtual-max-height' as string]: 'min(72vh, 64rem)' }}>
          <DataGrid controller={grid} showToolbar={false} />
        </div>
      </Surface>

      {/* Execution detail drawer (opened by row click). */}
      <Dialog
        isOpen={openExecutionId !== null}
        onClose={() => setOpenExecutionId(null)}
        placement="right"
        size="wide"
        aria-label={t('PIPELINES.EXECUTIONS.DETAIL.TITLE')}
      >
        {openExecutionId && (
          <ExecutionDetail
            executionId={openExecutionId}
            layout="drawer"
            onClose={() => setOpenExecutionId(null)}
            // The step/tab deep link belongs to the execution the URL named. A
            // row the user clicked afterwards is a different run, so re-applying
            // the step name there would open an unrelated (or absent) step.
            stepName={openExecutionId === initialExecutionId ? initialStepName : undefined}
            tab={openExecutionId === initialExecutionId ? initialTab : undefined}
          />
        )}
      </Dialog>

      {/* Re-drive dialog (Resume / Re-run + definition choice) — F4. */}
      <RedriveDialog
        execution={redriveTarget}
        isOpen={redriveTarget !== null}
        onClose={() => setRedriveTarget(null)}
      />

      {/* Abort confirmation for a running execution. */}
      <AbortDialog
        execution={abortTarget}
        isOpen={abortTarget !== null}
        onClose={() => setAbortTarget(null)}
      />
    </div>
  );
}
