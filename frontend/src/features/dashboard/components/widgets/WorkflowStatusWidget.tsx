/**
 * WorkflowStatusWidget Component
 *
 * A scrollable, filterable table of pipeline executions — the same shape as the
 * Executions Hub (`ExecutionList`), trimmed to the columns that fit a dashboard
 * widget: workflow name, status, date and the object (asset) the run touched.
 * Rows open the clicked execution's detail drawer in the Hub
 * (`/workflows/executions?executionId=…`).
 *
 * It replaces the previous layout, which rendered one narrow card per execution
 * in the horizontal-fill grid — that grid deliberately forbids vertical scroll,
 * so runs beyond the first column were reachable only by scrolling sideways.
 * The table owns a nested vertical scroll container instead (the widget shell
 * stays `overflow-y-hidden`; a child scroller works inside it).
 *
 * Live updates: `useExecutionWebSocket` invalidates `executionKeys.lists()` on
 * `execution.status` / `execution.step` frames, and this table's query lives
 * under that key prefix — so new and updated runs land without a refresh. When
 * the socket isn't delivering we fall back to polling, matching the Hub.
 *
 * Config:
 * - `maxItems` (number): page size; defaults to 50.
 * - `status` (string[]): the selected statuses. This is the SAME filter key the
 *   widget header's status filter writes, so the header drives the query
 *   directly — the widget has no second status control of its own. Multi-value:
 *   the list goes on the wire comma-separated (`status=failed,timed_out`) and
 *   matches any of them.
 */

import { useEffect, useMemo, useState } from 'react';
import { Activity } from 'lucide-react';
import { useNavigate } from '@tanstack/react-router';
import { useQueryErrorResetBoundary } from '@tanstack/react-query';
import { useExecutionsInfinite } from '@/features/pipelines/api/executions';
import { useExecutionWebSocket, StatusPill } from '@/features/pipelines';
import type { Execution } from '@/features/pipelines/types';
import { formatDateTime } from '@/shared/utils/format';
import { useI18n } from '@/i18n';
import { Button, Input, Skeleton } from '@/shared/components/ui/primitives';
import {
  DataGrid,
  useDataGrid,
  useInfiniteListAdapter,
  type DataGridColumnDef,
} from '@/shared/components/ui/data-grid';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { EmptyState } from '../EmptyState';
import type { BaseWidgetProps } from '../../types';
import { useWidgetConfig } from '../../hooks/useWidgetConfig';
import { useAssetDisplayEnrichment } from '../../hooks/useFavoriteEnrichment';
import { logger } from '@/utils/logger';

/** Default page size — the widget shows a deep list, not a preview. */
const FALLBACK_MAX_ITEMS = 50;

/**
 * Cap on per-row asset-name lookups.
 *
 * The executions list carries `involvedAssets` as bare ids, so object names
 * need one lookup each. Bounding it keeps a widget that mounts on every
 * dashboard load from firing a request per row; rows past the cap fall back to
 * showing the id.
 */
const MAX_ENRICHED_ASSETS = 30;

/** The asset a run is "about" — the first involved/input asset it reports. */
function primaryAssetId(execution: Execution): string | undefined {
  return execution.involvedAssets?.[0] ?? execution.inputSubjects?.[0]?.assetId;
}

export function WorkflowStatusWidget({ widgetId }: BaseWidgetProps) {
  const { t } = useI18n(['dashboard', 'workflows', 'common']);
  const navigate = useNavigate();
  const { reset } = useQueryErrorResetBoundary();
  const { getFilter } = useWidgetConfig(widgetId);

  const maxItems = useMemo<number>(() => {
    const configured = getFilter<number>('maxItems');
    return typeof configured === 'number' && configured > 0 ? configured : FALLBACK_MAX_ITEMS;
  }, [getFilter]);

  // The widget header's status filter is the ONLY status control — it writes
  // the same `status` filter key this reads, so a header selection narrows the
  // query on the next render.
  const statuses = useMemo<string[]>(() => getFilter<string[]>('status') ?? [], [getFilter]);

  const [search, setSearch] = useState('');

  const debouncedSearch = useDebouncedValue(search);

  const filters = useMemo(
    () => ({
      ...(debouncedSearch ? { q: debouncedSearch } : {}),
      // Comma-separated multi-value: the API ORs the listed statuses, so every
      // selection in the header's multi-select is honoured.
      ...(statuses.length > 0 ? { status: statuses.join(',') } : {}),
      sort_by: 'start_time',
      sort_order: 'desc' as const,
    }),
    [debouncedSearch, statuses]
  );

  // Tracked result props: the adapter reads `data`, whose identity changes
  // exactly when a refetch brought different rows (structural sharing), so a
  // live refetch repaints real changes and an unchanged one costs no render.
  const query = useExecutionsInfinite(filters, { pageSize: maxItems });
  const server = useInfiniteListAdapter<Execution>(query);

  // Live updates over the tenant-wide executions channel; degrades to polling.
  const live = useExecutionWebSocket();
  const refetch = query.refetch;
  useEffect(() => {
    if (!live.refetching) return;
    const id = setInterval(() => void refetch(), 5000);
    return () => clearInterval(id);
  }, [live.refetching, refetch]);

  // Resolve object names for the loaded rows (ids only in the list payload).
  const assetIds = useMemo(() => {
    const ids: string[] = [];
    for (const row of server.rows) {
      const id = primaryAssetId(row);
      if (id && !ids.includes(id)) ids.push(id);
      if (ids.length >= MAX_ENRICHED_ASSETS) break;
    }
    return ids;
  }, [server.rows]);
  const { byItemId } = useAssetDisplayEnrichment(assetIds);

  const columns = useMemo<DataGridColumnDef<Execution>[]>(
    () => [
      {
        id: 'pipeline',
        accessorKey: 'pipelineName',
        header: t('WIDGETS.WORKFLOW_STATUS.TABLE.WORKFLOW'),
        enableSorting: false,
        cell: ({ row }) => (
          <span className="block truncate text-text" title={row.original.pipelineName}>
            {row.original.pipelineName}
          </span>
        ),
      },
      {
        id: 'status',
        accessorKey: 'status',
        header: t('WIDGETS.WORKFLOW_STATUS.TABLE.STATUS'),
        enableSorting: false,
        cell: ({ row }) => <StatusPill status={row.original.status} />,
      },
      {
        id: 'object',
        // The value is what the cell shows (the name once it has loaded). The grid
        // re-renders a row only when a cell VALUE changes, so with the id as the value
        // the name arrived and the cell kept showing the raw id.
        accessorFn: (r) => {
          const id = primaryAssetId(r);
          return id ? (byItemId.get(id)?.displayName ?? id) : '';
        },
        header: t('WIDGETS.WORKFLOW_STATUS.TABLE.OBJECT'),
        enableSorting: false,
        cell: ({ row }) => {
          const id = primaryAssetId(row.original);
          if (!id) return <span className="text-text-tertiary">—</span>;
          const name = byItemId.get(id)?.displayName;
          return (
            <span className="block truncate text-text-secondary" title={name ?? id}>
              {name ?? id}
            </span>
          );
        },
      },
      {
        id: 'startTime',
        accessorKey: 'startTime',
        header: t('WIDGETS.WORKFLOW_STATUS.TABLE.DATE'),
        enableSorting: false,
        cell: ({ row }) => (
          <span className="text-text-secondary whitespace-nowrap">
            {row.original.startTime ? formatDateTime(row.original.startTime) : '—'}
          </span>
        ),
      },
    ],
    [t, byItemId]
  );

  const openExecutionDetail = (execution: Execution) => {
    logger.debug('[WorkflowStatusWidget] Opening execution detail', {
      executionId: execution.executionId,
    });
    void navigate({
      to: '/workflows/executions',
      search: { executionId: execution.executionId },
    });
  };

  const grid = useDataGrid<Execution>({
    gridId: 'dashboard.workflowStatus',
    columns,
    getRowId: (r) => r.executionId,
    server,
    onRowClick: openExecutionDetail,
    features: useMemo(() => ({ sorting: false }), []),
    // NO `virtualizationThreshold`, deliberately — so this widget always renders the
    // RAC body and never swaps bodies mid-session.
    //
    // It used to be 50, the same number as the default page size, and the test is
    // `rows > threshold`: the first page rendered the non-scrolling table and
    // pressing "Load more" crossed to the virtualized body, changing the scroll
    // model and the header's behaviour underneath the reader.
    //
    // Matching the full-page lists (which all use 0 + an explicit
    // `--dg-virtual-max-height`) is NOT right here. The virtualized body owns its
    // own scroller sized from that var, which nests a second scrollbar inside the
    // widget's; and it needs real layout, which jsdom has none of, so the
    // widget's row-rendering tests would only pass against a mocked virtualizer.
    // A dashboard widget shows one page of 50 rows — the RAC body's job.
    'aria-label': t('WIDGETS.WORKFLOW_STATUS.TITLE'),
  });

  const goToExecutionsHub = () => {
    void navigate({ to: '/workflows/executions' });
  };

  if (query.isLoading) {
    return (
      <div className="h-full p-4 space-y-2">
        {Array.from({ length: 5 }).map((_, i) => (
          <Skeleton key={i} variant="rectangular" height="32px" />
        ))}
      </div>
    );
  }

  if (query.isError) {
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

  const hasFilter = search !== '' || statuses.length > 0;

  return (
    <div className="h-full flex flex-col">
      {/* Filter row. Half the previous top gap — the widget header already
          supplies the separation, so `pt-2` read as a dead band. The status
          filter lives in the widget HEADER (WidgetFilterSlot), not here. */}
      <div className="flex items-center gap-2 px-3 pt-1 pb-1 shrink-0">
        <Input
          size="sm"
          aria-label={t('WIDGETS.WORKFLOW_STATUS.TABLE.SEARCH_LABEL')}
          placeholder={t('WIDGETS.WORKFLOW_STATUS.TABLE.SEARCH_PLACEHOLDER')}
          value={search}
          onChange={(v) => setSearch(v)}
          className="flex-1 min-w-0"
        />
      </div>

      {/* Scrollable table. The widget shell is overflow-y-hidden by design
          (F2.3), so the table owns its own vertical scroller. No horizontal
          padding: the table spans the full widget width so the columns get
          every pixel available.

          This is the ONLY scroller: the RAC body's `.dg-scroll` has no height
          bound, so it grows to its content and this element does the scrolling.
          Do not add a second one. */}
      <div className="flex-1 min-h-0 overflow-y-auto">
        {server.rows.length === 0 ? (
          <EmptyState
            icon={<Activity className="w-10 h-10" />}
            title={
              hasFilter
                ? t('WIDGETS.WORKFLOW_STATUS.NO_MATCHES')
                : t('WIDGETS.WORKFLOW_STATUS.EMPTY_TITLE')
            }
            description={
              hasFilter
                ? t('WIDGETS.WORKFLOW_STATUS.NO_MATCHES_DESC')
                : t('WIDGETS.WORKFLOW_STATUS.EMPTY_DESC')
            }
          />
        ) : (
          <DataGrid controller={grid} />
        )}
      </div>

      <div className="px-3 pb-2 pt-1 border-t border-border shrink-0">
        <Button variant="ghost" size="sm" onPress={goToExecutionsHub}>
          {t('WIDGETS.WORKFLOW_STATUS.VIEW_ALL')}
        </Button>
      </div>
    </div>
  );
}
