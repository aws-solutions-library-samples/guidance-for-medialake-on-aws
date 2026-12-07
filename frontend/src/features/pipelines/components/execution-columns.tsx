/**
 * Execution list — data-grid column definitions.
 *
 * Cell rendering mirrors the previous hand-rolled `ExecutionList` table.
 *
 * SORTABILITY LIVES ON THE COLUMN. A column is sortable iff it declares
 * `meta.sortField` — the backend field name to sort by. `useDataGrid` reads it to
 * decide whether to offer the header affordance (server mode), and
 * `serverSortParams` reads the same value to build the query params, so the two
 * cannot disagree. Do NOT also set `enableSorting`: it overrides the derivation and
 * reintroduces the drift this replaced (a separate `EXECUTION_SORT_FIELD` map plus
 * per-column `enableSorting: false` had to be edited in lockstep, and had already
 * fallen out of step — `end_time` was accepted by the API and unreachable from the
 * UI because it was in the allowlist but not the map).
 *
 * The backend allowlist is `_VALID_EXECUTION_SORT_FIELDS` in
 * `backend/src/pipelines/infra/search_client.py`; every `sortField` below must
 * appear in it.
 */

import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import { formatDateTime, formatTimestampFull } from '@/shared/utils';
import { StatusPill } from './StatusPill';
import { formatTriggerSource } from './triggerSourceLabel';
import type { Execution } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

/**
 * Column whose timestamp resolves ties in every other sort (the grid's
 * `secondarySort`). Status and duration are low-cardinality, so sorting by either
 * leaves large blocks of rows in no defined order; falling back to "then most
 * recent first" is both stable to read and what a triage user expects.
 */
export const EXECUTION_TIEBREAK_COLUMN = 'startTime';

/**
 * Show the distinguishing tail of an execution id. Ids are
 * `{pipelineId}-{16-hex-suffix}`; the pipeline-id prefix repeats across every
 * row, so we render `…-{last 16}` (the unique suffix) — the full id is the
 * cell's title for copy/inspect.
 */
export function shortExecutionId(executionId: string, tail = 16): string {
  if (executionId.length <= tail) return executionId;
  return `…-${executionId.slice(-tail)}`;
}

/**
 * Timestamp format for this table: the shared `formatDateTime` default stops at
 * minutes, which is useless next to a Duration column measured in seconds — two runs
 * 40s apart read as the same instant, and ordering by Started looked arbitrary.
 */
const TIMESTAMP_FORMAT: Intl.DateTimeFormatOptions = {
  year: 'numeric',
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
};

export function formatDuration(seconds?: number): string {
  if (seconds == null) return '—';
  if (seconds < 60) return `${seconds}s`;
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return secs > 0 ? `${mins}m ${secs}s` : `${mins}m`;
}

export function buildExecutionColumns(t: TFn): DataGridColumnDef<Execution>[] {
  return [
    {
      id: 'executionId',
      accessorKey: 'executionId',
      header: t('PIPELINES.EXECUTIONS.TABLE.EXECUTION_ID'),
      // Hidden by default (opt-in via the column manager). The id is prefixed
      // with the pipeline id, which is identical across rows — show the last 16
      // chars (the unique execution suffix) with a leading ellipsis so the
      // distinguishing part is visible.
      enableHiding: true,
      meta: { align: 'center', width: 170 },
      cell: ({ row }) => (
        <span className="font-mono text-xs text-text" title={row.original.executionId}>
          {shortExecutionId(row.original.executionId)}
        </span>
      ),
    },
    {
      id: 'pipeline',
      accessorKey: 'pipelineName',
      header: t('PIPELINES.EXECUTIONS.TABLE.PIPELINE'),
      // The one left-aligned column: it is the row's identity, and a ragged left
      // edge is what makes a list scannable. Widest flexible track so names fit on
      // one line — the bounded columns below give up their surplus for it.
      //
      // Sortable on `pipeline_name`, which the API resolves to the `.keyword`
      // sub-field (the document's `pipeline_name` is `text`, and sorting `text` is an
      // OpenSearch error rather than an odd order). This is the companion to filtering
      // by pipeline: having narrowed to a few pipelines, "show me them one block at a
      // time" is the next question, and the list had no way to ask it.
      //
      // `sortNulls: 'last'` because the projection treats `pipeline_name` as OPTIONAL
      // (`playback_state.build_state_document` puts it in `optional`, via
      // `item.get(...)`), so a run whose name never made it into the document has no
      // value to sort on. Stated rather than left to the datastore default: an unnamed
      // row leading an A–Z sort reads as a bug in the sort, and the cell shows nothing
      // to explain itself.
      meta: { sortField: 'pipeline_name', sortNulls: 'last', width: 'minmax(0, 2.5fr)' },
      cell: ({ row }) => <span className="text-text">{row.original.pipelineName}</span>,
    },
    {
      id: 'pipelineVersion',
      accessorFn: (r) => r.pipelineVersion,
      header: t('PIPELINES.EXECUTIONS.TABLE.VERSION'),
      // "v1" needs almost nothing; a 1fr share was stealing room from Pipeline.
      meta: { align: 'center', width: 84 },
      cell: ({ row }) => (
        <span className="text-text-secondary">
          {row.original.pipelineVersion != null
            ? t('PIPELINES.EXECUTIONS.TABLE.VERSION_VALUE', {
                version: row.original.pipelineVersion,
              })
            : '—'}
        </span>
      ),
    },
    {
      id: 'assets',
      accessorFn: (r) => r.involvedAssets?.length ?? 0,
      header: t('PIPELINES.EXECUTIONS.TABLE.ASSETS'),
      meta: { align: 'center', width: 96 },
      cell: ({ row }) => {
        const count = row.original.involvedAssets?.length ?? 0;
        return (
          <span className="text-text-secondary">
            {count > 0
              ? t('PIPELINES.EXECUTIONS.TABLE.ASSETS_COUNT', { count })
              : t('PIPELINES.EXECUTIONS.TABLE.ASSETS_NONE')}
          </span>
        );
      },
    },
    {
      id: 'status',
      accessorKey: 'status',
      header: t('PIPELINES.EXECUTIONS.TABLE.STATUS'),
      meta: { sortField: 'status', align: 'center', width: 128 },
      // StatusPill is the single status source of truth — the exec
      // status is a subset of the node enum, so it renders directly.
      cell: ({ row }) => <StatusPill status={row.original.status} />,
    },
    {
      id: 'startTime',
      accessorKey: 'startTime',
      header: t('PIPELINES.EXECUTIONS.TABLE.STARTED'),
      // 216px: the formatted string measures 174px plus 32px of cell padding, so a
      // 200px track wrapped it to two lines and put every row at 67px.
      meta: { sortField: 'start_time', align: 'center', width: 216 },
      cell: ({ row }) => (
        <span className="text-text-secondary" title={formatTimestampFull(row.original.startTime)}>
          {row.original.startTime ? formatDateTime(row.original.startTime, TIMESTAMP_FORMAT) : '—'}
        </span>
      ),
    },
    {
      id: 'endTime',
      accessorFn: (r) => r.endTime,
      header: t('PIPELINES.EXECUTIONS.TABLE.ENDED'),
      // Sortable: the API has always accepted `end_time`, it was just unreachable.
      // `sortNulls: 'last'` because an in-flight run has no end yet — without it an
      // ascending sort puts every RUNNING execution above every finished one, which
      // reads as "these ended first" and is the opposite of useful.
      meta: { sortField: 'end_time', sortNulls: 'last', align: 'center', width: 216 },
      // In-flight runs have no end yet; show a dash.
      cell: ({ row }) => (
        <span className="text-text-secondary" title={formatTimestampFull(row.original.endTime)}>
          {row.original.endTime ? formatDateTime(row.original.endTime, TIMESTAMP_FORMAT) : '—'}
        </span>
      ),
    },
    {
      id: 'duration',
      accessorFn: (r) => r.durationSeconds,
      header: t('PIPELINES.EXECUTIONS.TABLE.DURATION'),
      // Same null story as `endTime` — a running execution has no duration.
      meta: { sortField: 'duration_seconds', sortNulls: 'last', align: 'center', width: 96 },
      cell: ({ row }) => (
        <span className="text-text-secondary">{formatDuration(row.original.durationSeconds)}</span>
      ),
    },
    {
      id: 'trigger',
      accessorFn: (r) => r.triggerSource,
      header: t('PIPELINES.EXECUTIONS.TABLE.TRIGGER'),
      // Flexible too: "Connectors — Object ingested" wrapped to two lines at a 1fr
      // share, which is what forced every row to ~67px.
      meta: { align: 'center', width: 'minmax(0, 2fr)' },
      cell: ({ row }) => {
        // Formatted for reading; the raw machine value stays on the title so a
        // user debugging a filter can still see exactly what was recorded.
        const { label, title } = formatTriggerSource(row.original.triggerSource);
        return (
          <span className="text-text-secondary" title={title || undefined}>
            {label || '—'}
          </span>
        );
      },
    },
  ];
}
