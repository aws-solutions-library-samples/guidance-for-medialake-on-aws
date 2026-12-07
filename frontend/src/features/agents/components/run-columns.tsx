/**
 * RunTable columns `Run`. Each row opens the run detail.
 */

import { Link } from '@tanstack/react-router';

import { Chip } from '@/shared/components/ui/primitives';
import { formatCurrency, formatDateTime, formatTimestampFull } from '@/shared/utils/format';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import type { RunRow } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

const STATUS_VARIANTS: Record<string, 'success' | 'danger' | 'warning' | 'primary' | 'default'> = {
  completed: 'success',
  running: 'primary',
  starting: 'primary',
  'awaiting-input': 'warning',
  'awaiting-approval': 'warning',
  'awaiting-authorization': 'warning',
  failed: 'danger',
  'outcome-unknown': 'danger',
  partial: 'warning',
  cancelled: 'default',
};

const tokens = (row: RunRow) =>
  (row.usageSummary?.inputTokens ?? 0) + (row.usageSummary?.outputTokens ?? 0);

function durationSeconds(row: RunRow): number | null {
  if (!row.endedAt || !row.startedAt) return null;
  const ms = new Date(row.endedAt).getTime() - new Date(row.startedAt).getTime();
  return Number.isFinite(ms) && ms >= 0 ? ms / 1000 : null;
}

/**
 * `includeAgent` adds the Agent column, for a table that spans agents. The
 * agent name is read from the row, not a closure: the grid memoizes columns.
 */
export function buildRunColumns(
  t: TFn,
  options: { includeAgent?: boolean } = {}
): DataGridColumnDef<RunRow>[] {
  const agent: DataGridColumnDef<RunRow>[] = options.includeAgent
    ? [
        {
          id: 'agent',
          header: t('MONITORING.TH_AGENT'),
          accessorFn: (row) => row.agentName || row.agentId || '',
          cell: ({ row }) => (
            <span className="block truncate text-text">
              {row.original.agentName || row.original.agentId || '—'}
            </span>
          ),
        },
      ]
    : [];
  return [
    {
      id: 'run',
      header: t('MONITORING.TH_RUN'),
      accessorKey: 'id',
      cell: ({ row }) => (
        <Link
          to="/workflows/agents/runs/$runId"
          params={{ runId: row.original.id }}
          className="font-mono text-xs underline"
        >
          {row.original.id}
        </Link>
      ),
    },
    ...agent,
    {
      id: 'status',
      accessorKey: 'status',
      header: t('MONITORING.TH_STATUS'),
      cell: ({ row }) => (
        <Chip size="sm" variant={STATUS_VARIANTS[row.original.status] || 'default'}>
          {row.original.status}
        </Chip>
      ),
    },
    {
      id: 'kind',
      accessorKey: 'kind',
      header: t('MONITORING.TH_KIND'),
      cell: ({ row }) => <span className="text-text-secondary">{row.original.kind}</span>,
    },
    {
      id: 'model',
      accessorFn: (row) => row.modelProfileId ?? '',
      header: t('MONITORING.TH_MODEL'),
      cell: ({ row }) => (
        <span className="block truncate text-text">
          {row.original.modelProfileId || t('MONITORING.MODEL_UNKNOWN')}
        </span>
      ),
    },
    {
      id: 'tokens',
      accessorFn: tokens,
      header: t('MONITORING.TH_TOKENS'),
      cell: ({ row }) => (
        <span className="text-text-secondary">{tokens(row.original).toLocaleString()}</span>
      ),
    },
    {
      id: 'duration',
      accessorFn: (row) => durationSeconds(row) ?? -1,
      header: t('MONITORING.TH_DURATION'),
      cell: ({ row }) => {
        const seconds = durationSeconds(row.original);
        return (
          <span className="text-text-secondary">
            {seconds == null
              ? '—'
              : t('MONITORING.DURATION_SECONDS', { value: seconds.toFixed(1) })}
          </span>
        );
      },
    },
    {
      id: 'cost',
      // Unknown sorts below a genuine zero.
      accessorFn: (row) =>
        row.usageSummary?.cost == null ? -1 : Number(row.usageSummary.cost) || 0,
      header: t('MONITORING.TH_COST'),
      meta: { align: 'right' },
      cell: ({ row }) => {
        const usage = row.original.usageSummary ?? {};
        if (usage.cost != null) {
          return (
            <span className="tabular-nums text-text">
              {formatCurrency(String(usage.cost), usage.currency || 'USD')}
            </span>
          );
        }
        if (usage.pricePending || tokens(row.original) > 0) {
          // Consumption with no price yet is not the same claim as "free".
          return (
            <span className="text-text-tertiary text-xs">{t('MONITORING.COST_UNPRICED')}</span>
          );
        }
        return <span className="text-text-tertiary">—</span>;
      },
    },
    {
      id: 'startedAt',
      accessorKey: 'startedAt',
      header: t('MONITORING.TH_STARTED'),
      cell: ({ row }) => (
        <span
          className="text-text-secondary text-xs"
          title={formatTimestampFull(row.original.startedAt)}
        >
          {row.original.startedAt ? formatDateTime(row.original.startedAt) : '—'}
        </span>
      ),
    },
  ];
}
