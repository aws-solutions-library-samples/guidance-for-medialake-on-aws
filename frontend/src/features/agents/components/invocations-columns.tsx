/**
 * Invocations table — data-grid column definitions.
 *
 * Used by the monitoring tab in AgentDetailPage to display invocation history
 * with sortable columns, consistent styling, and localized dates.
 */

import { Link } from '@tanstack/react-router';
import { Chip } from '@/shared/components/ui/primitives';
import { formatCurrency, formatDateTime, formatTimestampFull } from '@/shared/utils/format';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import type { InvocationRow } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

/**
 * Status to chip colour.
 *
 * Keyed on BOTH vocabularies, lowercased. The API reports the conformed set - SUCCEEDED,
 * FAILED, IN_PROGRESS, CANCELLED - on every tier, while this domain's stored rows use
 * `completed`/`failed`/`timeout`. Keying on only one made every chip fall through to
 * 'default' and render grey, which is how a failed run and a successful one came to look
 * identical on screen.
 *
 * `timeout` has no conformed equivalent - it collapses into FAILED - so a row that still
 * carries the raw spelling keeps its distinct warning colour, and one that has been
 * conformed reads as the failure it is.
 */
const STATUS_VARIANTS: Record<string, 'success' | 'danger' | 'warning' | 'primary' | 'default'> = {
  // conformed
  succeeded: 'success',
  failed: 'danger',
  in_progress: 'primary',
  cancelled: 'default',
  // this domain's stored spellings
  completed: 'success',
  success: 'success',
  error: 'danger',
  timeout: 'warning',
  running: 'primary',
};

/**
 * Agent and Model columns, for a list that spans more than one agent.
 *
 * Both sort on what the reader sees. The agent column sorts on the NAME rather
 * than the id, because sorting a visible column by a hidden value looks broken to
 * the person doing the sorting.
 */
function buildAttributionColumns(t: TFn): DataGridColumnDef<InvocationRow>[] {
  return [
    {
      id: 'agent',
      header: t('MONITORING.TH_AGENT'),
      accessorFn: (row) => row.agentName || row.agentId,
      cell: ({ row }) => (
        <div className="min-w-0">
          <p className="truncate text-text">{row.original.agentName || row.original.agentId}</p>
          {/* The id stays visible but subordinate when a name is known: it is what
              an operator needs for a log search. Suppressed when it would just
              repeat the line above. */}
          {row.original.agentName && row.original.agentName !== row.original.agentId ? (
            <p className="truncate text-xs text-text-tertiary">{row.original.agentId}</p>
          ) : null}
        </div>
      ),
    },
    {
      id: 'modelId',
      accessorKey: 'modelId',
      header: t('MONITORING.TH_MODEL'),
      cell: ({ row }) => (
        // The full id in a tooltip: these are long (us.anthropic.claude-...-v1:0)
        // and the distinguishing part is often the tail, so a bare truncation
        // would make two different models look identical.
        <span className="block truncate text-text" title={row.original.modelId}>
          {row.original.modelId || t('MONITORING.MODEL_UNKNOWN')}
        </span>
      ),
    },
  ];
}

/**
 * Columns for the invocations table.
 *
 * `includeAttribution` adds Agent and Model columns. Off by default because the
 * per-agent monitoring tab already knows whose invocations it is showing — an
 * Agent column there is a column of one repeated value. The DOMAIN-level list
 * spans agents, where omitting it means a reader cannot tell whose run a row is,
 * which is what the first version of that tab shipped with.
 *
 * The agent NAME is read from the row (`agentName`), not resolved by a closure
 * passed in here: the grid memoizes its columns, so a closure captured before the
 * agent list loads keeps an empty map and every row shows its raw id forever.
 */
export function buildInvocationColumns(
  t: TFn,
  options: { includeAttribution?: boolean } = {}
): DataGridColumnDef<InvocationRow>[] {
  return [
    // One Fabric run is one invocation, keyed by the run id.
    {
      id: 'run',
      header: t('MONITORING.TH_RUN'),
      accessorKey: 'invocationId',
      cell: ({ row }) => (
        <Link
          to="/workflows/agents/runs/$runId"
          params={{ runId: row.original.invocationId }}
          className="font-mono text-xs underline"
        >
          {row.original.invocationId}
        </Link>
      ),
    },
    ...(options.includeAttribution ? buildAttributionColumns(t) : []),
    {
      id: 'status',
      accessorKey: 'status',
      header: t('MONITORING.TH_STATUS'),
      cell: ({ row }) => {
        const status = String(row.original.status ?? '');
        // Lowercased for lookup, so a conformed SUCCEEDED and a stored 'completed' both
        // resolve rather than one of them silently going grey.
        const variant = STATUS_VARIANTS[status.toLowerCase()] || 'default';
        return (
          <Chip size="sm" variant={variant}>
            {status.replace(/_/g, ' ').toLowerCase()}
          </Chip>
        );
      },
    },
    {
      id: 'kind',
      accessorKey: 'kind',
      header: t('MONITORING.TH_KIND'),
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)] capitalize">{row.original.kind}</span>
      ),
    },
    {
      id: 'tokens',
      accessorFn: (row) => row.inputTokens + row.outputTokens,
      header: t('MONITORING.TH_TOKENS'),
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">
          {(row.original.inputTokens + row.original.outputTokens).toLocaleString()}
        </span>
      ),
    },
    {
      id: 'durationMs',
      accessorKey: 'durationMs',
      header: t('MONITORING.TH_DURATION'),
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">
          {row.original.durationMs > 0
            ? t('MONITORING.DURATION_SECONDS', {
                value: (row.original.durationMs / 1000).toFixed(1),
              })
            : '—'}
        </span>
      ),
    },
    {
      id: 'cost',
      // Sorts on the number, with unknown below a genuine zero — the same
      // convention as the model usage grids. Sorting the rendered text would rank
      // "$9" above "$10" and put the words above every amount.
      accessorFn: (row) => (row.costAmount == null ? -1 : Number.parseFloat(row.costAmount) || 0),
      header: t('MONITORING.TH_COST'),
      meta: { align: 'right' },
      cell: ({ row }) => {
        const { costAmount, costCurrency, costFactCount, inputTokens, outputTokens } = row.original;

        if (costAmount != null) {
          return (
            <span className="tabular-nums text-text">
              {formatCurrency(costAmount, costCurrency || 'USD')}
            </span>
          );
        }

        // Keyed on the COST fields, not on token counts. A turn can consume
        // dimensions that have no tokens at all — AgentCore runtime seconds,
        // memory events, gateway invocations are all real spend with
        // inputTokens + outputTokens === 0 — so gating on tokens rendered a plain
        // "—" for them and hid both states below on exactly the runs where the
        // accounting gap is hardest to notice. Tokens are now only a fallback
        // signal for the unreconciled case, where by definition no fact exists to
        // prove consumption happened.
        const factCount = costFactCount ?? 0;
        const consumedSomething = factCount > 0 || inputTokens + outputTokens > 0;

        // Something was consumed but no cost fact was recorded: this run's money is
        // missing from the totals. Warning-toned because it is not a property of
        // the run, it is a gap in the accounting.
        if (consumedSomething && !factCount) {
          return (
            <span className="text-warning text-xs" title={t('MONITORING.COST_UNRECONCILED_HINT')}>
              {t('MONITORING.COST_UNRECONCILED')}
            </span>
          );
        }

        // Facts exist but carried no price — a known gap, already counted as
        // unpriced in the domain rollup, and NOT the same claim as "free".
        if (consumedSomething) {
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
          className="text-[var(--color-text-secondary)] text-xs"
          title={formatTimestampFull(row.original.startedAt)}
        >
          {row.original.startedAt ? formatDateTime(row.original.startedAt) : '—'}
        </span>
      ),
    },
  ];
}
