/**
 * PipelineRunsDock — canvas-side pipeline execution history.
 *
 * A right-side drawer, opened from the canvas header, listing THIS pipeline's
 * executions. Selecting a run opens it as a canvas Visual Replay at its as-ran version
 * via the `?executionId=` search param.
 *
 * Everything that narrows the list is applied SERVER-SIDE through the same endpoint and
 * the same filter chrome as the Executions page, so a status or date filter searches the
 * whole hot window rather than whichever page happened to load. Rows page in with a
 * cursor and stay live over the per-pipeline realtime channel, falling back to polling
 * when the socket is down. Query building and stats live in `runsDockModel`.
 */

import { useEffect, useMemo, useState } from 'react';
import { clsx } from 'clsx';
import { useNavigate, useSearch } from '@tanstack/react-router';
import { ExternalLink, RefreshCw, WifiOff, X } from 'lucide-react';
import {
  Button,
  Dialog,
  Select,
  SelectItem,
  Skeleton,
  Switch,
  Tooltip,
} from '@/shared/components/ui/primitives';
import {
  AppliedFilterChips,
  CUSTOM_RANGE_ID,
  DateRangeFilter,
  FilterBar,
  FilterField,
  FilterMultiSelect,
  isDateRangeActive,
  resolveDateRange,
  type AppliedFilterChip,
  type CustomDateRange,
  type DateRangePreset,
} from '@/shared/components/filters';
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { formatDuration, formatRelativeTime } from '@/shared/utils/format';
import {
  EXECUTIONS_STALE_TIME_MS,
  useExecutionFacets,
  useExecutionsInfinite,
} from '../api/executions';
import { useExecutionWebSocket } from '../hooks/useExecutionWebSocket';
import { StatusPill } from './StatusPill';
import { formatRunTimestamp } from './runStepModel';
import { formatTriggerSource } from './triggerSourceLabel';
import {
  DOCK_STATUS_VALUES,
  dockListFilters,
  dockMatchingCount,
  dockNarrowingFilters,
  dockStats,
  isListableInDock,
  runDurationSeconds,
  type DockSortOrder,
} from './runsDockModel';
import type { Execution, ExecutionStatus } from '../types';

interface PipelineRunsDockProps {
  pipelineId: string;
  isOpen: boolean;
  onClose: () => void;
  /**
   * Start with test runs listed. Off unless the host says otherwise, the same as
   * the Executions page — the two used to open with opposite defaults, so one
   * pipeline showed different run counts in each. A host that is itself showing
   * a test run turns it on, so that run is in its own list.
   */
  defaultIncludeTest?: boolean;
}

/** Same windows the Executions page offers, so the two surfaces read alike. */
const RANGE_PRESETS: readonly DateRangePreset[] = [
  { id: 'all', hours: null },
  { id: '1h', hours: 1 },
  { id: '24h', hours: 24 },
  { id: '7d', hours: 24 * 7 },
  { id: '30d', hours: 24 * 30 },
];
const DEFAULT_RANGE = 'all';

/** 50 rows fill the drawer with room to scroll without making "Load more" a chore. */
const DOCK_PAGE_SIZE = 50;

/** Statuses surfaced as clickable counts in the stats strip. */
const STAT_STATUSES: readonly ExecutionStatus[] = ['succeeded', 'failed', 'running'];

export function PipelineRunsDock({
  pipelineId,
  isOpen,
  onClose,
  defaultIncludeTest = false,
}: PipelineRunsDockProps) {
  const { t } = useI18n(['workflows', 'common']);

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      placement="right"
      size="lg"
      // The body owns its padding and its scroll region: the list scrolls under a
      // fixed header and toolbar instead of the whole drawer scrolling as one.
      className="flex flex-col overflow-clip p-0"
      aria-label={t('CANVAS.RUNS_DOCK.TITLE')}
    >
      {/* Mounted only while open, so nothing fetches, polls or subscribes for a
          hidden panel. */}
      {isOpen && (
        <RunsDockBody
          pipelineId={pipelineId}
          onClose={onClose}
          defaultIncludeTest={defaultIncludeTest}
        />
      )}
    </Dialog>
  );
}

function RunsDockBody({
  pipelineId,
  onClose,
  defaultIncludeTest,
}: {
  pipelineId: string;
  onClose: () => void;
  defaultIncludeTest: boolean;
}) {
  const { t } = useI18n(['workflows', 'common']);
  const navigate = useNavigate();
  const { executionId: currentExecutionId } = useSearch({ strict: false }) as {
    executionId?: string;
  };

  const [statuses, setStatuses] = useState<string[]>([]);
  const [range, setRange] = useState<string>(DEFAULT_RANGE);
  const [customRange, setCustomRange] = useState<CustomDateRange>({});
  // Off by default, like the Executions page, unless the host asked for them
  // (see `defaultIncludeTest`).
  const [includeTest, setIncludeTest] = useState(defaultIncludeTest);
  const [sortOrder, setSortOrder] = useState<DockSortOrder>('desc');

  // Resolved only when the selection changes: a relative preset against `Date.now()`
  // evaluated inline would put a moving value in the query key and refetch per render.
  const rangeBounds = useMemo(
    () => resolveDateRange(RANGE_PRESETS, range, customRange, DEFAULT_RANGE),
    [range, customRange]
  );

  const queryInput = { pipelineId, statuses, rangeBounds, includeTest, sortOrder };
  const query = useExecutionsInfinite(dockListFilters(queryInput), { pageSize: DOCK_PAGE_SIZE });
  const facetsQuery = useExecutionFacets(dockNarrowingFilters(queryInput));
  const stats = dockStats(facetsQuery.data);
  const matchingCount = dockMatchingCount(stats, statuses);

  const runs = (query.data?.pages ?? [])
    .flatMap((page) => page.data.items as Execution[])
    .filter(isListableInDock);

  // Live: the per-pipeline realtime channel invalidates the list as runs move. While
  // the socket is not delivering, poll at the cache's staleness window — faster would
  // only re-fetch pages the cache still considers fresh.
  const live = useExecutionWebSocket(pipelineId);
  const refetch = query.refetch;
  useEffect(() => {
    if (!live.refetching) return;
    const id = setInterval(() => void refetch(), EXECUTIONS_STALE_TIME_MS);
    return () => clearInterval(id);
  }, [live.refetching, refetch]);

  // A running row's elapsed time ticks without a refetch.
  const hasRunning = runs.some((run) => run.status === 'running');
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!hasRunning) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [hasRunning]);

  const statusOptions = DOCK_STATUS_VALUES.map((value) => ({
    value,
    label: t(`PIPELINES.EXECUTIONS.STATUS.${value.toUpperCase()}`),
    ...(stats.total !== null ? { count: stats.byStatus[value] ?? 0 } : {}),
  }));

  const rangeLabel = (id: string) =>
    id === CUSTOM_RANGE_ID
      ? t('PIPELINES.EXECUTIONS.FILTERS.RANGE.CUSTOM')
      : t(`PIPELINES.EXECUTIONS.FILTERS.RANGE.${id.toUpperCase()}`);

  const clearAll = () => {
    setStatuses([]);
    setRange(DEFAULT_RANGE);
    setCustomRange({});
    setIncludeTest(true);
  };

  // One chip per active narrowing, so nothing filters the list from behind a closed
  // control without saying so.
  const chips: AppliedFilterChip[] = statuses.map((value) => ({
    id: `status:${value}`,
    label: `${t('CANVAS.RUNS_DOCK.FILTER_STATUS')}: ${t(
      `PIPELINES.EXECUTIONS.STATUS.${value.toUpperCase()}`
    )}`,
    onRemove: () => setStatuses((prev) => prev.filter((v) => v !== value)),
  }));
  if (isDateRangeActive(range, customRange, DEFAULT_RANGE)) {
    chips.push({
      id: `range:${range}`,
      label: `${t('PIPELINES.EXECUTIONS.FILTERS.RANGE_LABEL')}: ${rangeLabel(range)}`,
      onRemove: () => {
        setRange(DEFAULT_RANGE);
        setCustomRange({});
      },
    });
  }
  // The chip marks a departure from how the panel opened, whichever way that is.
  if (includeTest !== defaultIncludeTest) {
    chips.push({
      id: includeTest ? 'include_test' : 'exclude_test',
      label: includeTest
        ? t('PIPELINES.EXECUTIONS.FILTERS.INCLUDING_TEST')
        : t('CANVAS.RUNS_DOCK.EXCLUDING_TEST'),
      onRemove: () => setIncludeTest(defaultIncludeTest),
    });
  }
  const isFiltered = chips.length > 0;

  const toggleStatus = (status: ExecutionStatus) =>
    setStatuses((prev) => (prev.length === 1 && prev[0] === status ? [] : [status]));

  const openReplay = (run: Execution) => {
    // The canvas hydrates the as-ran version from the execution's snapshot, so the id is
    // all the replay needs.
    onClose();
    navigate({
      to: '/workflows/canvas/$pipelineId',
      params: { pipelineId },
      search: { executionId: run.executionId },
    });
  };

  const openInExecutions = () => {
    onClose();
    // The Executions filter is by pipeline LINEAGE. Every run listed here is this
    // pipeline's, so any of them names it; a pipeline with no runs has nothing to
    // filter, and for a hand-made pipeline the lineage is the pipeline id anyway.
    const lineageId = runs.find((run) => run.pipelineLineageId)?.pipelineLineageId ?? pipelineId;
    navigate({ to: '/workflows/executions', search: { pipelines: lineageId } });
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* Header — fixed. */}
      <div className="flex shrink-0 items-start justify-between gap-3 border-b border-border px-5 pb-3 pt-5">
        <div className="min-w-0">
          <h2 className="text-lg font-semibold text-text">{t('CANVAS.RUNS_DOCK.TITLE')}</h2>
          <p className="text-xs text-text-secondary" aria-live="polite">
            {matchingCount === null
              ? '\u00A0'
              : t('CANVAS.RUNS_DOCK.COUNT', { count: matchingCount })}
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {live.showPausedIndicator && (
            <Tooltip content={t('PIPELINES.EXECUTIONS.LIVE.PAUSED')}>
              <span
                className="text-wf-status-warning inline-flex items-center"
                aria-label={t('PIPELINES.EXECUTIONS.LIVE.PAUSED')}
                role="img"
              >
                <WifiOff size={14} aria-hidden="true" />
              </span>
            </Tooltip>
          )}
          <Button variant="ghost" size="sm" onPress={openInExecutions}>
            <ExternalLink size={14} aria-hidden="true" />
            <span className="ml-1">{t('CANVAS.RUNS_DOCK.OPEN_IN_EXECUTIONS')}</span>
          </Button>
          <Button
            variant="ghost"
            size="icon"
            onPress={onClose}
            aria-label={t('CANVAS.RUNS_DOCK.CLOSE')}
          >
            <X size={16} aria-hidden="true" />
          </Button>
        </div>
      </div>

      {/* Toolbar — fixed. `shrink-0` is what keeps the list top-aligned: the controls
          size to their content instead of flexing into the free height. */}
      <div
        className="shrink-0 space-y-3 border-b border-border px-5 py-3"
        data-testid="runs-dock-toolbar"
      >
        <FilterBar>
          <FilterField label={t('CANVAS.RUNS_DOCK.FILTER_STATUS')} width="sm">
            <FilterMultiSelect
              presentation="field"
              label={t('CANVAS.RUNS_DOCK.FILTER_STATUS')}
              emptyValueLabel={t('CANVAS.RUNS_DOCK.FILTER_ALL')}
              options={statusOptions}
              value={statuses}
              onChange={setStatuses}
            />
          </FilterField>
          <FilterField label={t('PIPELINES.EXECUTIONS.FILTERS.RANGE_LABEL')} width="sm">
            <DateRangeFilter
              presentation="field"
              label={t('PIPELINES.EXECUTIONS.FILTERS.RANGE_LABEL')}
              presets={RANGE_PRESETS}
              value={range}
              onChange={setRange}
              custom={customRange}
              onCustomChange={setCustomRange}
              unfilteredId={DEFAULT_RANGE}
              presetLabel={rangeLabel}
              customLabel={t('PIPELINES.EXECUTIONS.FILTERS.RANGE.CUSTOM')}
            />
          </FilterField>
          <FilterField label={t('CANVAS.RUNS_DOCK.SORT')} width="sm">
            <Select
              aria-label={t('CANVAS.RUNS_DOCK.SORT')}
              selectedKey={sortOrder}
              onSelectionChange={(key) => setSortOrder((key as DockSortOrder) ?? 'desc')}
              items={[
                { id: 'desc', label: t('CANVAS.RUNS_DOCK.SORT_NEWEST') },
                { id: 'asc', label: t('CANVAS.RUNS_DOCK.SORT_OLDEST') },
              ]}
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
          </FilterField>
        </FilterBar>
        <Switch isSelected={includeTest} onChange={setIncludeTest}>
          {t('CANVAS.RUNS_DOCK.INCLUDE_TEST')}
        </Switch>
        <AppliedFilterChips chips={chips} onClearAll={clearAll} />

        {/* Stats — totals for this pipeline + range + scope. Each count doubles as a
            one-click status filter. */}
        <div
          className="grid grid-cols-4 gap-2"
          role="group"
          aria-label={t('CANVAS.RUNS_DOCK.STATS')}
        >
          <StatTile
            label={t('CANVAS.RUNS_DOCK.STATS_TOTAL')}
            value={stats.total}
            isActive={statuses.length === 0}
            onPress={() => setStatuses([])}
          />
          {STAT_STATUSES.map((status) => (
            <StatTile
              key={status}
              label={t(`PIPELINES.EXECUTIONS.STATUS.${status.toUpperCase()}`)}
              value={stats.total === null ? null : (stats.byStatus[status] ?? 0)}
              tone={status}
              isActive={statuses.length === 1 && statuses[0] === status}
              onPress={() => toggleStatus(status)}
            />
          ))}
        </div>
      </div>

      {/* List — the only scrolling region, starting directly under the toolbar. */}
      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-3" data-testid="runs-dock-list">
        {query.isLoading ? (
          <ul className="space-y-2" aria-label={t('CANVAS.RUNS_DOCK.LOADING')} aria-busy="true">
            {Array.from({ length: 6 }, (_, i) => (
              <li key={i}>
                <Skeleton variant="rectangular" height="3.5rem" />
              </li>
            ))}
          </ul>
        ) : query.isError ? (
          <div className="flex flex-col items-start gap-2 p-1" role="alert">
            <p className="text-sm text-wf-status-error">{t('CANVAS.RUNS_DOCK.ERROR')}</p>
            <Button variant="outline" size="sm" onPress={() => void query.refetch()}>
              <RefreshCw size={14} aria-hidden="true" />
              <span className="ml-1">{t('CANVAS.RUNS_DOCK.RETRY')}</span>
            </Button>
          </div>
        ) : runs.length === 0 ? (
          <div className="flex flex-col items-start gap-2 p-1">
            <p className="text-sm text-text-secondary">
              {isFiltered ? t('CANVAS.RUNS_DOCK.EMPTY_FILTERED') : t('CANVAS.RUNS_DOCK.EMPTY')}
            </p>
            {isFiltered && (
              <Button variant="outline" size="sm" onPress={clearAll}>
                {t('CANVAS.RUNS_DOCK.CLEAR_FILTERS')}
              </Button>
            )}
          </div>
        ) : (
          <>
            <ul className="space-y-2">
              {runs.map((run) => (
                <li key={run.executionId}>
                  <RunRow
                    run={run}
                    now={now}
                    isCurrent={run.executionId === currentExecutionId}
                    onOpen={() => openReplay(run)}
                  />
                </li>
              ))}
            </ul>
            {query.hasNextPage && (
              <div className="mt-3 flex justify-center">
                <Button
                  variant="outline"
                  size="sm"
                  onPress={() => void query.fetchNextPage()}
                  isDisabled={query.isFetchingNextPage}
                >
                  {query.isFetchingNextPage
                    ? t('CANVAS.RUNS_DOCK.LOADING_MORE')
                    : t('CANVAS.RUNS_DOCK.LOAD_MORE')}
                </Button>
              </div>
            )}
          </>
        )}
      </div>

      {/* Footer — fixed. */}
      <p className="shrink-0 border-t border-border px-5 py-2 text-xs text-text-secondary">
        {t('CANVAS.RUNS_DOCK.COLD_HINT')}
      </p>
    </div>
  );
}

const TONE_CLASSES: Partial<Record<ExecutionStatus, string>> = {
  succeeded: 'text-wf-status-success',
  failed: 'text-wf-status-error',
  running: 'text-wf-status-running',
};

function StatTile({
  label,
  value,
  tone,
  isActive,
  onPress,
}: {
  label: string;
  value: number | null;
  tone?: ExecutionStatus;
  isActive: boolean;
  onPress: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onPress}
      aria-pressed={isActive}
      className={clsx(
        surfaceClasses('raised', { hover: true, rounded: 'md' }),
        'flex flex-col items-start px-2 py-1.5 text-left',
        isActive && 'ring-2 ring-primary'
      )}
    >
      <span className="truncate text-xs text-text-secondary">{label}</span>
      <span className={clsx('text-base font-semibold tabular-nums', tone && TONE_CLASSES[tone])}>
        {value === null ? '—' : value}
      </span>
    </button>
  );
}

function RunRow({
  run,
  now,
  isCurrent,
  onOpen,
}: {
  run: Execution;
  now: number;
  isCurrent: boolean;
  onOpen: () => void;
}) {
  const { t } = useI18n(['workflows', 'common']);
  const duration = runDurationSeconds(run, now);
  const durationText = duration === null ? '—' : formatDuration(duration);
  const started = run.startTime ? formatRunTimestamp(run.startTime) : '—';
  const relative = run.startTime ? formatRelativeTime(run.startTime) : '';
  // Read the way the Executions list reads it ("Connectors — Object ingested"),
  // with the stored token on hover.
  const trigger = formatTriggerSource(run.triggerSource || run.triggerDetailType);
  const version = run.pipelineVersion;

  return (
    <button
      type="button"
      onClick={onOpen}
      aria-current={isCurrent ? 'true' : undefined}
      aria-label={t('CANVAS.RUNS_DOCK.OPEN_REPLAY_ROW', {
        time: started,
        status: t(`PIPELINES.EXECUTIONS.STATUS.${run.status.toUpperCase()}`),
      })}
      className={clsx(
        surfaceClasses('raised', { hover: true, rounded: 'md' }),
        'flex w-full flex-col gap-1.5 p-3 text-left',
        isCurrent && 'ring-2 ring-primary'
      )}
    >
      <span className="flex w-full items-center gap-2">
        <StatusPill status={run.status} />
        <span className="font-mono text-xs text-text" title={relative}>
          {started}
        </span>
        <span className="ml-auto shrink-0 text-xs tabular-nums text-text-secondary">
          {run.status === 'running'
            ? t('CANVAS.RUNS_DOCK.RUNNING_FOR', { duration: durationText })
            : durationText}
        </span>
      </span>
      {/* The file the run worked on, when the run recorded it: the one thing that
          tells two runs of this pipeline apart besides their start time. */}
      {run.subjectName && (
        <span
          className="w-full truncate text-sm text-text"
          title={run.subjectName}
          data-testid="runs-dock-file"
        >
          {run.subjectName}
        </span>
      )}
      <span className="flex w-full items-center gap-2 text-xs text-text-secondary">
        {relative && <span>{relative}</span>}
        {trigger.label && (
          <span className="truncate" title={trigger.title || undefined}>
            · {trigger.label}
          </span>
        )}
        <span className="ml-auto flex shrink-0 items-center gap-1.5">
          {run.isTest && (
            <span className="rounded border border-border px-1 text-micro-2 uppercase">
              {t('CANVAS.RUNS_DOCK.TEST_BADGE')}
            </span>
          )}
          {typeof version === 'number' && (
            <span className="font-mono">{t('CANVAS.RUNS_DOCK.VERSION', { version })}</span>
          )}
          {isCurrent && (
            <span className="font-medium text-text">{t('CANVAS.RUNS_DOCK.CURRENT')}</span>
          )}
        </span>
      </span>
    </button>
  );
}
