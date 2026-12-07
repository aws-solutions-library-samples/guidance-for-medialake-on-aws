/**
 * Agent cost breakdown — data-grid column definitions.
 *
 * On the central DataGrid rather than a hand-rolled grid, which is what gives the
 * breakdown sortable columns for free. Sorting matters here more than it looks:
 * the question a reader actually brings to this table is "what is costing me the
 * most", and answering it by eye across eight dimensions is the kind of thing a
 * table should do for you.
 */

import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import { formatCurrency, formatNumber } from '@/shared/utils';
import type { AgentCostDimension, DomainCostAgentRow } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

/**
 * Dimension identifiers from the shared `CostFact` contract, mapped to their
 * translated labels.
 *
 * A raw identifier that is missing here is rendered as-is rather than blanked: a
 * new backend dimension should show up as an unfamiliar name, not vanish from the
 * breakdown while still counting in the total.
 */
export const DIMENSION_LABEL_KEYS: Record<string, string> = {
  model_tokens: 'COST.DIMENSION_MODEL_TOKENS',
  agentcore_runtime: 'COST.DIMENSION_RUNTIME',
  agentcore_memory_events: 'COST.DIMENSION_MEMORY_EVENTS',
  agentcore_memory_retrievals: 'COST.DIMENSION_MEMORY_RETRIEVALS',
  agentcore_memory_storage: 'COST.DIMENSION_MEMORY_STORAGE',
  gateway_invocations: 'COST.DIMENSION_GATEWAY_INVOCATIONS',
  gateway_search: 'COST.DIMENSION_GATEWAY_SEARCH',
  gateway_tool_indexing: 'COST.DIMENSION_GATEWAY_TOOL_INDEXING',
};

export function dimensionLabel(dimension: string, t: TFn): string {
  const key = DIMENSION_LABEL_KEYS[dimension];
  return key ? t(key) : dimension;
}

export function buildCostColumns(
  t: TFn,
  currency: string
): DataGridColumnDef<AgentCostDimension>[] {
  return [
    {
      id: 'dimension',
      accessorKey: 'dimension',
      header: t('COST.TH_DIMENSION'),
      // A friendly, translated name — never the raw identifier when a label
      // exists for it.
      cell: ({ row }) => (
        <span className="text-text">{dimensionLabel(row.original.dimension, t)}</span>
      ),
    },
    {
      id: 'count',
      accessorKey: 'count',
      header: t('COST.TH_COUNT'),
      meta: { align: 'right' },
      cell: ({ row }) => (
        <span className="tabular-nums text-text">{formatNumber(row.original.count)}</span>
      ),
    },
    {
      id: 'unpriced',
      accessorKey: 'unpriced',
      header: t('COST.TH_UNPRICED'),
      meta: { align: 'right' },
      cell: ({ row }) => {
        const unpriced = row.original.unpriced;
        return (
          <span className={`tabular-nums ${unpriced > 0 ? 'text-warning' : 'text-text-tertiary'}`}>
            {formatNumber(unpriced)}
          </span>
        );
      },
    },
    {
      id: 'amount',
      // Sorted on the NUMERIC value, not the formatted string: sorting the
      // rendered text would order "$9" above "$10" lexicographically.
      accessorFn: (row) => Number.parseFloat(row.amount) || 0,
      header: t('COST.TH_AMOUNT'),
      meta: { align: 'right' },
      cell: ({ row }) => (
        <span className="tabular-nums text-text">
          {formatCurrency(row.original.amount, currency)}
        </span>
      ),
    },
  ];
}

/**
 * Columns for the per-AGENT rollup on the domain usage tab.
 *
 * Deliberately not `buildCostColumns` with a different accessor: the first column
 * is an agent, and an agent is named by a human-readable name that the rollup
 * endpoint does not carry (it aggregates facts, which store only the id).
 *
 * The name arrives PRE-RESOLVED on the row rather than through a lookup function
 * passed in here. The grid memoizes its columns, so a closure captured on the
 * first render keeps whatever the name map held at that moment — and since the
 * cost rollup resolves before the agent list, that map was empty and every row
 * showed its raw id permanently. Row data re-renders; a captured closure does not.
 */
export function buildDomainAgentColumns(
  t: TFn,
  currency: string
): DataGridColumnDef<DomainCostAgentRow>[] {
  return [
    {
      id: 'agentId',
      header: t('USAGE.TH_AGENT'),
      // Sorts and filters on the NAME the reader sees. Sorting a visible column
      // by a hidden raw id looks broken to the person doing the sorting. No
      // `accessorKey: 'agentId'` alongside it: accessorFn silently wins, so
      // having both declared two sort sources where only one applies.
      accessorFn: (row) => row.agentName,
      cell: ({ row }) => (
        <div className="min-w-0">
          <p className="truncate text-text">{row.original.agentName}</p>
          {/* The id stays visible but subordinate: it is what an operator needs
              for a log search, and what the name is resolved from. */}
          <p className="truncate text-xs text-text-tertiary">{row.original.agentId}</p>
        </div>
      ),
    },
    {
      id: 'count',
      accessorKey: 'count',
      header: t('USAGE.TH_RECORDS'),
      meta: { align: 'right' },
      cell: ({ row }) => (
        <span className="tabular-nums text-text">{formatNumber(row.original.count)}</span>
      ),
    },
    {
      id: 'unpriced',
      accessorKey: 'unpriced',
      header: t('USAGE.TH_UNPRICED'),
      meta: { align: 'right' },
      cell: ({ row }) => {
        const unpriced = row.original.unpriced;
        return (
          <span className={`tabular-nums ${unpriced > 0 ? 'text-warning' : 'text-text-tertiary'}`}>
            {formatNumber(unpriced)}
          </span>
        );
      },
    },
    {
      id: 'amount',
      header: t('USAGE.TH_AMOUNT'),
      meta: { align: 'right' },
      // Sort on the NUMBER, not the formatted string: "$9" above "$10" is what
      // lexical ordering gives, and money columns exist to be ranked. No
      // `accessorKey` alongside it — accessorFn wins silently, so declaring both
      // states two different sort sources and only one of them is real.
      //
      // A non-numeric amount sorts as -1 rather than NaN: every NaN comparison is
      // false, so a single unparseable row makes the comparator inconsistent and
      // the whole column's order arbitrary. -1 keeps it below a genuine zero,
      // which is the convention the other cost grids use for "unknown".
      accessorFn: (row) => {
        const amount = Number(row.amount);
        return Number.isFinite(amount) ? amount : -1;
      },
      cell: ({ row }) => (
        <span className="tabular-nums text-text">
          {formatCurrency(row.original.amount, currency)}
        </span>
      ),
    },
  ];
}
