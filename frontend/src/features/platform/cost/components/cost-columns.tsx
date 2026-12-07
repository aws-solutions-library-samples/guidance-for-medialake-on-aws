/**
 * Cross-domain cost breakdown — data-grid column definitions.
 */

import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import { formatCurrency, formatNumber } from '@/shared/utils';

import type { CostGroup } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

/**
 * Dimension identifiers from the shared `CostFact` contract.
 *
 * Duplicated from the agents feature deliberately rather than imported across a
 * feature boundary: this screen groups by DOMAIN as well as dimension, and the
 * agents panel only ever shows dimensions. An unrecognised value falls through to
 * the raw identifier either way, so a new backend dimension appears as an
 * unfamiliar name instead of vanishing from a breakdown it still counts toward.
 */
const DIMENSION_LABEL_KEYS: Record<string, string> = {
  model_tokens: 'COST.DIMENSION_MODEL_TOKENS',
  agentcore_runtime: 'COST.DIMENSION_RUNTIME',
  agentcore_memory_events: 'COST.DIMENSION_MEMORY_EVENTS',
  agentcore_memory_retrievals: 'COST.DIMENSION_MEMORY_RETRIEVALS',
  agentcore_memory_storage: 'COST.DIMENSION_MEMORY_STORAGE',
  gateway_invocations: 'COST.DIMENSION_GATEWAY_INVOCATIONS',
  gateway_search: 'COST.DIMENSION_GATEWAY_SEARCH',
  gateway_tool_indexing: 'COST.DIMENSION_GATEWAY_TOOL_INDEXING',
};

/**
 * A readable label for a group.
 *
 * A domain group arrives as its Iceberg namespace (`ex2_dev_agents_cost`), which is
 * an implementation detail rather than a name anyone should have to read. The
 * middle segment is the domain, so it is lifted out and the surrounding prefix and
 * purpose suffix dropped — falling back to the raw value if the shape is not what
 * this expects, rather than mangling it into something misleading.
 */
export function groupLabel(label: string, groupBy: 'domain' | 'dimension', t: TFn): string {
  if (groupBy === 'dimension') {
    const key = DIMENSION_LABEL_KEYS[label];
    return key ? t(key) : label;
  }
  const match = /^[a-z0-9]+_[a-z0-9]+_(.+)_cost$/.exec(label);
  return match ? match[1].replace(/_/g, ' ') : label;
}

export function buildCostGroupColumns(
  t: TFn,
  groupBy: 'domain' | 'dimension',
  currency: string
): DataGridColumnDef<CostGroup>[] {
  return [
    {
      id: 'label',
      accessorKey: 'label',
      header: groupBy === 'domain' ? t('COST.TH_DOMAIN') : t('COST.TH_DIMENSION'),
      cell: ({ row }) => (
        // Friendly name first; the raw namespace stays available on hover, because
        // it is what an operator needs when cross-checking against Athena.
        <span className="text-text capitalize" title={row.original.label}>
          {groupLabel(row.original.label, groupBy, t)}
        </span>
      ),
    },
    {
      id: 'amount',
      // Sorted on the numeric value: sorting the formatted string would rank "$9"
      // above "$10".
      accessorFn: (row) => Number.parseFloat(row.amount) || 0,
      header: t('COST.TH_AMOUNT'),
      meta: { align: 'right' },
      cell: ({ row }) => (
        <span className="tabular-nums text-text">
          {formatCurrency(row.original.amount, currency)}
        </span>
      ),
    },
    {
      id: 'pricedFacts',
      accessorKey: 'pricedFacts',
      header: t('COST.TH_PRICED_FACTS'),
      meta: { align: 'right' },
      cell: ({ row }) => (
        <span className="tabular-nums text-text">{formatNumber(row.original.pricedFacts)}</span>
      ),
    },
    {
      id: 'unpricedFacts',
      accessorKey: 'unpricedFacts',
      header: t('COST.TH_UNPRICED_FACTS'),
      meta: { align: 'right' },
      cell: ({ row }) => {
        const unpriced = row.original.unpricedFacts;
        return (
          <span className={`tabular-nums ${unpriced > 0 ? 'text-warning' : 'text-text-tertiary'}`}>
            {formatNumber(unpriced)}
          </span>
        );
      },
    },
  ];
}
