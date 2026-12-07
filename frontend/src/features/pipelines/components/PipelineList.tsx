/**
 * PipelineList — pipelines on the shared data-grid (server mode).
 *
 * Cursor-paginated + virtualized via `usePipelinesInfinite` +
 * `useInfiniteListAdapter`, matching the executions and teams grids. Search,
 * status, tag and sort are all REAL server params: the list was previously one
 * unpaginated `useList` fetch, which silently capped the page at the backend's
 * default 20 rows and discarded the cursor entirely.
 *
 * Provides edit (navigate to canvas) and delete actions per row.
 */

import { useState, useCallback, useEffect, useMemo } from 'react';
import { Surface, Input, Button, Dialog } from '@/shared/components/ui/primitives';
import {
  AppliedFilterChips,
  FilterBar,
  FilterField,
  FilterMultiSelect,
} from '@/shared/components/filters';
import type { AppliedFilterChip } from '@/shared/components/filters';
import {
  DataGrid,
  DataGridToolbar,
  useDataGrid,
  useInfiniteListAdapter,
  serverSortParams,
} from '@/shared/components/ui/data-grid';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { useI18n } from '@/i18n';
import { Workflow, Pencil, Trash2, Play, Pause } from 'lucide-react';
import { useNavigate, useSearch } from '@tanstack/react-router';
import {
  usePipelinesInfinite,
  useDeletePipeline,
  useEnablePipeline,
  useDisablePipeline,
} from '../api';
import { useUserLabels } from '@/features/review/hooks/useUserLabels';
// Version currency (Templates): ONE bulk call for the page, and the two
// renderings both come from the templates feature so no surface drifts.
import { useTemplateUpdateAvailability } from '@/features/templates/api/updateAvailability';
import {
  useNodeUpdateAvailability,
  type NodeUpdateRef,
} from '@/features/workflow-canvas/api/nodeUpdateAvailability';
import { pipelineNodeVersionPairs } from '../model/nodeVersionRefs';
import { buildPipelineColumns } from './pipeline-columns';
import {
  PIPELINE_INITIAL_COLUMN_VISIBILITY,
  PIPELINE_ROW_ESTIMATE,
  PIPELINE_SORT_FIELDS,
  TRIGGER_TYPE_LABEL_KEYS,
} from './pipelineListConfig';
import { PromotionDiffModal } from './PromotionDiffModal';
import { PermissionGate, usePermission } from '@/authorization';
import { logger } from '@/utils/logger';
import type { SortingState } from '@tanstack/react-table';
import type { Pipeline, PipelineStatus, EnvironmentAlias } from '../types';
import type { PipelineListFilters } from '../api';

// Server-mode constants

/**
 * Rows per cursor page.
 *
 * The endpoint caps `pageSize` at 100 and defaults to 20. 100 is the ceiling on
 * purpose: a page small enough to sit entirely inside the virtualizer's prefetch
 * window makes the grid fetch the next page before the user has scrolled, so a
 * short page costs an extra round trip rather than saving one.
 */
const PIPELINES_PAGE_SIZE = 100;

/**
 * Default sort: pipeline name, A→Z.
 *
 * Sorting is now a REAL server param (`name` → `name.keyword` in the endpoint's
 * sort allowlist), so the alphabetical default is computed over the whole result
 * set and paged in order — not the old browser-side sort over a single truncated
 * page of an arbitrary 20 rows. The grid's initial `sort_by`/`sort_order` and the
 * first request therefore agree: `name asc`.
 *
 * Name-first is the right default for a list people scan to FIND a pipeline by
 * what it is called; `updated_at desc` (the endpoint's own default, still one
 * click away in the Updated column) answers "what changed recently" instead.
 */
const DEFAULT_SORTING: SortingState = [{ id: 'name', desc: false }];

/**
 * Grid sorting → the endpoint's `sort_by` / `sort_order`.
 *
 * Snake_case on purpose: these two params are NOT aliased to camelCase by the
 * route (unlike `pageSize`), and the camelCase spellings are silently ignored —
 * the request succeeds and comes back sorted by `updated_at`.
 *
 * A column with no `sortField` yields no params at all, so the backend keeps its
 * own default rather than being asked for something it would clamp.
 */
function pipelineSortParams(
  sorting: SortingState
): Pick<PipelineListFilters, 'sort_by' | 'sort_order'> {
  // Built here rather than exported from the columns module: a COMPUTED export
  // from a `.tsx` file trips react-refresh's only-export-components rule, which
  // allows literal constants only.
  const sortableColumns = Object.entries(PIPELINE_SORT_FIELDS).map(([id, sortField]) => ({
    id,
    meta: { sortField },
  }));
  const sort = serverSortParams(sorting, sortableColumns);
  return sort ? { sort_by: sort.field, sort_order: sort.order } : {};
}

// Status filter options

// No 'ALL' sentinel: an empty selection IS "all", and `emptyValueLabel` says so on
// the trigger. Nine in-flight provisioning states are deliberately absent — they are
// transient, so a filter for them would almost always return nothing.
const STATUS_OPTIONS: Array<{ value: PipelineStatus; labelKey: string }> = [
  { value: 'draft', labelKey: 'PIPELINES.STATUS.DRAFT' },
  { value: 'deployed', labelKey: 'PIPELINES.STATUS.DEPLOYED' },
  { value: 'failed', labelKey: 'PIPELINES.STATUS.FAILED' },
  { value: 'paused', labelKey: 'PIPELINES.STATUS.PAUSED' },
  { value: 'deleting', labelKey: 'PIPELINES.STATUS.DELETING' },
];

// Component

export interface PipelineListProps {
  /**
   * Reports how many rows are loaded and whether more pages remain, so the page
   * header can show a count. Cursor-paged, so "loaded" is all anyone can honestly
   * claim — see the header's rendering of it.
   */
  onLoadedChange?: (state: { loaded: number; hasMore: boolean }) => void;
}

export function PipelineList({ onLoadedChange }: PipelineListProps = {}) {
  const { t } = useI18n(['workflows', 'common']);
  const navigate = useNavigate();
  const [search, setSearch] = useState('');
  // Every keystroke is now a real request, so the free-text boxes are debounced.
  // The discrete filters (status, sort) apply immediately.
  const debouncedSearch = useDebouncedValue(search);
  // Arrays because the shared control is a multi-select. Status is single-value ON
  // THE WIRE (the route takes one), so only the first selection is sent — same
  // compromise the users grid makes. Triggers is genuinely multi-value: the API ORs
  // the listed kinds.
  const [statusFilter, setStatusFilter] = useState<string[]>([]);
  const [triggerFilter, setTriggerFilter] = useState<string[]>([]);
  const [sorting, setSorting] = useState<SortingState>(DEFAULT_SORTING);
  const [deleteTarget, setDeleteTarget] = useState<Pipeline | null>(null);
  // Promote flow entry point from a list-row chip. The
  // modal renders the server-composed diff; enforcement stays on the
  // alias-move operation server-side.
  const [promotionTarget, setPromotionTarget] = useState<{
    pipeline: Pipeline;
    alias: EnvironmentAlias;
  } | null>(null);
  // Affordance-only mirror: hide the promote entry point when the
  // caller cannot manage aliases. The server decision is authoritative.
  const { can } = usePermission();
  const canPromote = can('manage', 'Workflow');

  // Tag filter — normalized lowercase to match the tenant-scoped
  // governance tag values stored on pipelines.
  // Tag has no field in the filter bar any more; it is set by pressing a tag badge
  // on a row and cleared from the applied-chips row, so the affordance that was
  // already there does the work a text input was duplicating.
  const [tagFilter, setTagFilter] = useState('');
  const normalizedTag = tagFilter.trim().toLowerCase();

  // Memoized because it is the query key: an unstable identity is harmless for
  // TanStack (keys compare by value) but it also feeds `useMemo` deps below.
  //
  // `q`, not `search` — the wire name the route actually declares. Sort is
  // translated from the grid's sorting state through the columns' `sortField`,
  // so an unsortable column cannot silently ask for a sort the backend ignores.
  // "Used by" deep link from the preset library. Read as the INITIAL
  // narrowing, then owned locally so the chip below can remove it — a URL-owned
  // value the user cannot clear is a filter that looks stuck.
  const { usesPreset: linkedPreset } = useSearch({ strict: false }) as {
    usesPreset?: string;
  };
  const [usesPreset, setUsesPreset] = useState<string | undefined>(linkedPreset);

  const filters = useMemo<PipelineListFilters>(
    () => ({
      ...(debouncedSearch ? { q: debouncedSearch } : {}),
      // Narrowed, not validated: the options this control offers are built from
      // STATUS_OPTIONS, which is typed `PipelineStatus`.
      ...(statusFilter[0] ? { status: statusFilter[0] as PipelineStatus } : {}),
      ...(triggerFilter.length ? { trigger_types: triggerFilter.join(',') } : {}),
      ...(normalizedTag ? { tag: normalizedTag } : {}),
      // "Used by" arrives as a URL param, not a control: the preset
      // library's detail drawer links here. Read once as an initial narrowing
      // rather than mirrored into a control, because there is no preset picker on
      // this page to render its current value into — the applied chip below is
      // what makes the narrowing visible and removable.
      ...(usesPreset ? { usesPreset } : {}),
      ...pipelineSortParams(sorting),
    }),
    [debouncedSearch, statusFilter, triggerFilter, normalizedTag, usesPreset, sorting]
  );

  const query = usePipelinesInfinite(filters, { pageSize: PIPELINES_PAGE_SIZE });
  const server = useInfiniteListAdapter<Pipeline>(query);
  const pipelines = server.rows;

  const loaded = pipelines.length;
  const hasMore = Boolean(query.hasNextPage);
  useEffect(() => {
    onLoadedChange?.({ loaded, hasMore });
  }, [loaded, hasMore, onLoadedChange]);

  // Version currency (Templates): one bulk question
  // for the whole page — never a request per row, never a flag stored on the
  // pipeline record. Templates resolves lineage itself from these runtime refs.
  const currencyRefs = useMemo(
    () =>
      pipelines.map((pipeline) => ({
        destination: 'pipelines',
        runtimeResourceId: pipeline.pipelineId,
      })),
    [pipelines]
  );
  const currencyQuery = useTemplateUpdateAvailability(currencyRefs);
  // Render currency only after the answer for the current ref set has settled.
  // This suppresses same-key cache revalidation, changed-key placeholder data,
  // paused/offline reads, and refetch failures rather than presenting any of
  // those historical answers as current.
  const currencyByRef =
    currencyQuery.isFetching ||
    currencyQuery.isPending ||
    currencyQuery.isPaused ||
    currencyQuery.isPlaceholderData ||
    currencyQuery.isRefetchError
      ? undefined
      : currencyQuery.data;

  // Node-version update-availability (update-availability standardization): the
  // distinct {nodeId, version} pairs across every pipeline on the page, asked in
  // one bulk call. The gate (per row, in the columns) decides which pipelines
  // actually surface a count — a template-current pipeline shows none.
  //
  // Sourced from the indexed `nodeVersions` projection, NOT `configuration`: the
  // list payload omits `configuration` entirely, so reading it here produced an
  // always-empty ref set and the count chip could never appear. `configuration`
  // is still honoured when present (a caller that already holds the full record).
  const nodeUpdateRefs = useMemo(() => {
    const seen = new Set<string>();
    const refs: NodeUpdateRef[] = [];
    for (const pipeline of pipelines) {
      for (const pair of pipelineNodeVersionPairs(pipeline)) {
        if (seen.has(pair.key)) continue;
        seen.add(pair.key);
        refs.push({ nodeId: pair.nodeId, version: pair.version });
      }
    }
    return refs;
  }, [pipelines]);
  const { data: nodeUpdatesByRef } = useNodeUpdateAvailability(nodeUpdateRefs);

  // Resolve recorded principals name-first. The shared resolver degrades to the
  // raw id when this caller cannot list users or teams, so the grid never loses
  // an identity merely because directory access is unavailable.
  const { resolveUser, resolveTeam } = useUserLabels();

  const deletePipeline = useDeletePipeline();
  const enablePipeline = useEnablePipeline();
  const disablePipeline = useDisablePipeline();

  const handleEdit = useCallback(
    (pipeline: Pipeline) => {
      const id = pipeline.pipelineId;
      // The editable canvas is the path-param route (`/workflows/canvas/$pipelineId`).
      // `/workflows/canvas` (with a `?pipelineId` search) resolves to the index
      // route, which opens a *new* empty pipeline and ignores the id.
      navigate({ to: '/workflows/canvas/$pipelineId', params: { pipelineId: id } });
    },
    [navigate]
  );

  const handleDeleteConfirm = useCallback(() => {
    if (!deleteTarget) return;
    const id = deleteTarget.pipelineId;
    deletePipeline.mutate(id, {
      onSuccess: () => {
        logger.info('[PipelineList] Pipeline deleted', { pipelineId: id });
        setDeleteTarget(null);
      },
      onError: () => {
        setDeleteTarget(null);
      },
    });
  }, [deleteTarget, deletePipeline]);

  const handleToggleActive = useCallback(
    (pipeline: Pipeline) => {
      const id = pipeline.pipelineId;
      if (pipeline.active) {
        disablePipeline.mutate(id, {
          onError: (error) => {
            logger.error('[PipelineList] toggle failed', { error });
          },
        });
      } else {
        enablePipeline.mutate(id, {
          onError: (error) => {
            logger.error('[PipelineList] toggle failed', { error });
          },
        });
      }
    },
    [enablePipeline, disablePipeline]
  );

  // Actions cell. Kept as a rendered cell rather than the grid's `rowActions`
  // so the buttons stay `PermissionGate`-wrapped (a declarative gate per action,
  // as before) and right-aligned under a centred header — see pipeline-columns.
  const renderActions = useCallback(
    (pipeline: Pipeline) => (
      <>
        <PermissionGate action="update" subject="Workflow">
          <Button
            size="sm"
            variant="ghost"
            onPress={() => handleToggleActive(pipeline)}
            aria-label={
              pipeline.active ? t('PIPELINES.ACTIONS.DISABLE') : t('PIPELINES.ACTIONS.ENABLE')
            }
            isDisabled={
              (enablePipeline.isPending && enablePipeline.variables === pipeline.pipelineId) ||
              (disablePipeline.isPending && disablePipeline.variables === pipeline.pipelineId)
            }
          >
            {pipeline.active ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
          </Button>
        </PermissionGate>
        <PermissionGate action="update" subject="Workflow">
          <Button
            size="sm"
            variant="ghost"
            onPress={() => handleEdit(pipeline)}
            aria-label={t('PIPELINES.ACTIONS.EDIT')}
          >
            <Pencil className="w-3.5 h-3.5" />
          </Button>
        </PermissionGate>
        <PermissionGate action="delete" subject="Workflow">
          <Button
            size="sm"
            variant="ghost"
            onPress={() => setDeleteTarget(pipeline)}
            aria-label={t('PIPELINES.ACTIONS.DELETE')}
            className="text-danger hover:text-danger"
          >
            <Trash2 className="w-3.5 h-3.5" />
          </Button>
        </PermissionGate>
      </>
    ),
    [t, handleToggleActive, handleEdit, enablePipeline, disablePipeline]
  );

  const columns = useMemo(
    () =>
      buildPipelineColumns({
        t,
        currencyByRef,
        nodeUpdatesByRef,
        resolveUser,
        resolveTeam,
        onTagPress: setTagFilter,
        canPromote,
        onPromote: setPromotionTarget,
        renderActions,
      }),
    [t, currencyByRef, nodeUpdatesByRef, resolveUser, resolveTeam, canPromote, renderActions]
  );

  // Sorting and the column manager are exactly what the hand-rolled table could
  // not offer; `persistViewState` remembers each user's chrome.
  //
  // `density` was passed here too and did nothing: it is not a `DataGridFeatures`
  // key. Grids are dense by default and density is a per-grid decision in code,
  // not a user toggle, so the flag only type-checked because `useMemo` hid it
  // from excess-property checking.
  const features = useMemo(() => ({ sorting: true, reordering: true }), []);

  const statusOptions = useMemo(
    () => STATUS_OPTIONS.map((option) => ({ value: option.value, label: t(option.labelKey) })),
    [t]
  );

  const triggerOptions = useMemo(
    () =>
      Object.entries(TRIGGER_TYPE_LABEL_KEYS).map(([value, labelKey]) => ({
        value,
        label: t(labelKey),
      })),
    [t]
  );

  // What IS filtered, which the controls cannot answer for the tag axis at all —
  // it has no field in the bar, so without a chip a tag filter would be invisible
  // and unclearable.
  const appliedChips = useMemo(() => {
    const chips: AppliedFilterChip[] = [];
    for (const value of statusFilter) {
      chips.push({
        id: `status:${value}`,
        label: `${t('PIPELINES.FILTERS.STATUS_LABEL')}: ${
          statusOptions.find((o) => o.value === value)?.label ?? value
        }`,
        onRemove: () => setStatusFilter((prev) => prev.filter((v) => v !== value)),
      });
    }
    for (const value of triggerFilter) {
      chips.push({
        id: `trigger:${value}`,
        label: `${t('PIPELINES.FILTERS.TRIGGERS_LABEL')}: ${
          triggerOptions.find((o) => o.value === value)?.label ?? value
        }`,
        onRemove: () => setTriggerFilter((prev) => prev.filter((v) => v !== value)),
      });
    }
    if (normalizedTag) {
      chips.push({
        id: `tag:${normalizedTag}`,
        label: `${t('PIPELINES.FILTERS.TAG_LABEL')}: ${normalizedTag}`,
        onRemove: () => setTagFilter(''),
      });
    }
    if (usesPreset) {
      // Named, and removable. The narrowing arrives from another page, so without a
      // chip the list would silently show a subset with nothing on screen saying
      // why — the worst version of a filter.
      chips.push({
        id: `preset:${usesPreset}`,
        label: `${t('PIPELINES.FILTERS.USES_PRESET_LABEL')}: ${usesPreset.split('@')[0]}`,
        onRemove: () => setUsesPreset(undefined),
      });
    }
    return chips;
  }, [statusFilter, triggerFilter, normalizedTag, usesPreset, statusOptions, triggerOptions, t]);

  const clearAllFilters = useCallback(() => {
    setSearch('');
    setStatusFilter([]);
    setTriggerFilter([]);
    setTagFilter('');
    setUsesPreset(undefined);
  }, []);

  const stateRenderers = useMemo(
    () => ({
      empty: (
        <div className="flex flex-col items-center justify-center py-12 px-4">
          <div className="w-12 h-12 rounded-full bg-primary/10 flex items-center justify-center mb-3">
            <Workflow className="w-6 h-6 text-primary" />
          </div>
          <h3 className="text-base font-semibold text-text mb-1">{t('PIPELINES.EMPTY.TITLE')}</h3>
          <p className="text-text-secondary text-sm text-center max-w-md">
            {t('PIPELINES.EMPTY.DESCRIPTION')}
          </p>
        </div>
      ),
    }),
    [t]
  );

  const grid = useDataGrid<Pipeline>({
    gridId: 'pipelines.list',
    columns,
    getRowId: (pipeline) => pipeline.pipelineId,
    server,
    features,
    stateRenderers,
    persistViewState: true,
    initialSorting: DEFAULT_SORTING,
    onSortingChange: setSorting,
    initialColumnVisibility: PIPELINE_INITIAL_COLUMN_VISIBILITY,
    virtualizationThreshold: 0,
    infiniteScroll: true,
    rowEstimate: PIPELINE_ROW_ESTIMATE,
    'aria-label': t('PIPELINES.TITLE'),
  });

  return (
    <div className="space-y-4" data-onboarding="pipelines-list">
      {/* Above the card, not inside it: the filter row is page chrome, so it stays on
          the page background and the card begins at the column headers — matching the
          users, teams and executions grids. */}
      <DataGridToolbar controller={grid}>
        <FilterBar>
          <FilterField label={t('PIPELINES.FILTERS.SEARCH_LABEL')} width="grow">
            <Input
              aria-label={t('PIPELINES.FILTERS.SEARCH_LABEL')}
              placeholder={t('PIPELINES.FILTERS.SEARCH_PLACEHOLDER')}
              value={search}
              onChange={(v) => setSearch(v)}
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
          <FilterField label={t('PIPELINES.FILTERS.TRIGGERS_LABEL')}>
            <FilterMultiSelect
              presentation="field"
              label={t('PIPELINES.FILTERS.TRIGGERS_LABEL')}
              emptyValueLabel={t('PIPELINES.FILTERS.ALL_TRIGGERS')}
              options={triggerOptions}
              value={triggerFilter}
              onChange={setTriggerFilter}
            />
          </FilterField>
        </FilterBar>
      </DataGridToolbar>

      {/* Renders nothing when nothing is applied, so it costs no vertical space in
          the default state. */}
      <AppliedFilterChips chips={appliedChips} onClearAll={clearAllFilters} />

      {/* The virtual scroller defaults to 32rem, a small window for a full-page
          list. Give it most of the viewport, leaving room for the heading and the
          filter row. */}
      <Surface variant="card">
        <div style={{ ['--dg-virtual-max-height' as string]: 'min(72vh, 64rem)' }}>
          <DataGrid controller={grid} showToolbar={false} />
        </div>
      </Surface>

      {/* Delete confirmation dialog */}
      <Dialog isOpen={!!deleteTarget} onClose={() => setDeleteTarget(null)} size="sm">
        <h2 className="text-lg font-semibold text-[var(--color-text)]">
          {t('PIPELINES.ACTIONS.DELETE')}
        </h2>
        <p className="mt-2 text-[var(--color-text-secondary)]">
          {t('common:CONFIRMATION.DELETE_MESSAGE')}
        </p>
        <div className="flex justify-end gap-2 pt-4">
          <Button variant="ghost" onPress={() => setDeleteTarget(null)}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="danger"
            onPress={handleDeleteConfirm}
            isDisabled={deletePipeline.isPending}
          >
            {deletePipeline.isPending ? '...' : t('common:ACTIONS.DELETE')}
          </Button>
        </div>
      </Dialog>

      {/* Guarded promote flow — list-row entry point */}
      {promotionTarget && (
        <PromotionDiffModal
          isOpen={!!promotionTarget}
          onClose={() => setPromotionTarget(null)}
          pipelineId={promotionTarget.pipeline.pipelineId}
          targetAlias={promotionTarget.alias}
        />
      )}
    </div>
  );
}
