/**
 * AgentCostPanel — what one agent actually cost, broken down by dimension.
 *
 * Served by the AGENTS domain (`GET /agents/{id}/cost`), not the Models Service.
 * An agent's spend spans model tokens AND AgentCore runtime, memory and gateway
 * calls, so no model-centric endpoint could answer "what did this agent cost" —
 * it only ever sees the token slice.
 *
 * Three things this panel is careful about, because each is a way a cost UI
 * quietly lies:
 *
 * 1. Amounts arrive as STRINGS and are parsed only at the moment of formatting,
 *    never accumulated. A per-token cost is routinely in the 1e-8 range, and
 *    summing those as JS numbers accrues error the user cannot see. The backend
 *    already totals it exactly, so the total shown is the backend's, never a
 *    re-addition of the rows.
 * 2. Unpriced consumption is shown as its own explicit figure rather than being
 *    folded in or hidden. Counting an unpriceable fact as zero reports a discount
 *    that never happened; hiding it makes real spend invisible.
 * 3. Money goes through `formatCurrency`, so a French UI reads "0,001234 $US"
 *    rather than the "$0.001234" a hardcoded symbol would produce.
 */

import { useMemo, useState } from 'react';

import { useQuery } from '@tanstack/react-query';

import { useI18n } from '@/i18n';
import { Button, Select, SelectItem, Spinner } from '@/shared/components/ui/primitives';
import { DataGrid, useDataGrid } from '@/shared/components/ui/data-grid';
import { formatCurrency, formatNumber } from '@/shared/utils';

import { agentKeys, getAgentCost } from '../api/agentsApi';
import type { AgentCostDimension } from '../types';
import { buildCostColumns } from './cost-columns';

/**
 * Selectable windows, as day counts back from today.
 *
 * Presets rather than two free-form date inputs: the backing store is the HOT
 * tier with a TTL, so most arbitrary ranges a date picker would allow are simply
 * empty, and offering them would invite a reader to conclude the spend was zero.
 * `0` means "everything in the hot window", which is what the endpoint returns
 * when no range is supplied.
 */
const RANGE_DAYS = [0, 1, 7, 30] as const;
type RangeDays = (typeof RANGE_DAYS)[number];

const RANGE_LABEL_KEYS: Record<RangeDays, string> = {
  0: 'COST.RANGE_ALL',
  1: 'COST.RANGE_1D',
  7: 'COST.RANGE_7D',
  30: 'COST.RANGE_30D',
};

/** ISO date `days` before today, or undefined for the unbounded hot window. */
function isoDaysAgo(days: RangeDays): string | undefined {
  if (days === 0) return undefined;
  const date = new Date();
  date.setUTCDate(date.getUTCDate() - days);
  return date.toISOString().slice(0, 10);
}

export function AgentCostPanel({ agentId }: { agentId: string }) {
  const { t } = useI18n('agents');
  const [rangeDays, setRangeDays] = useState<RangeDays>(0);

  const from = isoDaysAgo(rangeDays);
  const {
    data: cost,
    isLoading,
    isError,
    refetch,
    isFetching,
  } = useQuery({
    queryKey: [...agentKeys.detail(agentId), 'cost', rangeDays],
    queryFn: () => getAgentCost(agentId, from ? { from } : undefined),
    staleTime: 30 * 1000,
  });

  // Both identities memoized. buildCostColumns returns a NEW array on every
  // render and `cost?.dimensions ?? []` allocates a new one whenever dimensions
  // is absent — the exact condition AgentsUsagePanel documents and
  // InvocationLog.stability.test.tsx asserts against, where an unstable columns
  // or data identity drives the grid into a render → new-identity → render cycle
  // once sorting state changes. Re-renders are reachable here with no data change
  // at all: isFetching toggles on each Refresh press and the range Select sets
  // state.
  const currency = cost?.currency ?? 'USD';
  const columns = useMemo(() => buildCostColumns(t, currency), [t, currency]);
  const dimensionRows = useMemo(() => cost?.dimensions ?? [], [cost]);
  const controller = useDataGrid<AgentCostDimension>({
    gridId: 'agent-cost-dimensions',
    'aria-label': t('COST.TABLE_LABEL'),
    columns,
    getRowId: (row) => row.dimension,
    data: dimensionRows,
    // See CostPage: both filter features default to off, so the cost grids opt in.
    features: {
      globalFilter: true,
      columnFilters: true,
    },
    stateRenderers: {
      empty: (
        <div className="flex items-center justify-center h-full text-text-secondary text-sm py-8">
          {t('COST.EMPTY')}
        </div>
      ),
    },
  });

  if (isLoading) {
    return (
      <div className="flex justify-center py-12">
        <Spinner size="lg" />
      </div>
    );
  }

  if (isError || !cost) {
    return (
      <div className="flex flex-col items-start gap-3 py-4">
        <p className="text-sm text-text-secondary">{t('COST.LOAD_FAILED')}</p>
        {/* A retry affordance, not just a dead end: the common cause is a
            transient read, and the alternative is asking the user to reload the
            whole page. */}
        <Button size="sm" variant="secondary" onPress={() => void refetch()}>
          {t('COST.RETRY')}
        </Button>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-4 flex-1 overflow-y-auto">
      <div className="flex items-end justify-between gap-3 flex-wrap">
        <Select
          items={RANGE_DAYS.map((days) => ({
            id: String(days),
            name: t(RANGE_LABEL_KEYS[days]),
          }))}
          selectedKey={String(rangeDays)}
          onSelectionChange={(key) => setRangeDays(Number(key) as RangeDays)}
          aria-label={t('COST.RANGE_LABEL')}
          data-testid="agent-cost-range-select"
        >
          {(item: { id: string; name: string }) => (
            <SelectItem id={item.id}>{item.name}</SelectItem>
          )}
        </Select>
        <Button
          size="sm"
          variant="secondary"
          isDisabled={isFetching}
          onPress={() => void refetch()}
        >
          {isFetching ? t('COST.REFRESHING') : t('COST.REFRESH')}
        </Button>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-3 gap-3">
        <div className="surface-backdrop bg-surface-bg rounded-lg p-3 border border-border">
          <p className="text-xs text-text-tertiary">{t('COST.TOTAL')}</p>
          <p className="text-xl font-semibold text-text tabular-nums">
            {formatCurrency(cost.total, cost.currency)}
          </p>
        </div>
        <div className="surface-backdrop bg-surface-bg rounded-lg p-3 border border-border">
          <p className="text-xs text-text-tertiary">{t('COST.FACT_COUNT')}</p>
          <p className="text-xl font-semibold text-text tabular-nums">
            {formatNumber(cost.factCount)}
          </p>
        </div>
        <div className="surface-backdrop bg-surface-bg rounded-lg p-3 border border-border">
          <p className="text-xs text-text-tertiary">{t('COST.UNPRICED')}</p>
          <p
            className={`text-xl font-semibold tabular-nums ${
              cost.unpricedCount > 0 ? 'text-warning' : 'text-text'
            }`}
          >
            {formatNumber(cost.unpricedCount)}
          </p>
        </div>
      </div>

      {/* Stated, not implied: a hot-window figure read as a lifetime total is
          the most likely way this screen gets misunderstood. */}
      <p className="text-xs text-text-tertiary">{t('COST.WINDOW_NOTE')}</p>

      {cost.unpricedCount > 0 && (
        <div className="rounded-lg border border-warning/40 bg-warning/10 p-3">
          <p className="text-sm text-text">{t('COST.UNPRICED_WARNING')}</p>
        </div>
      )}

      {/* Only ever non-empty when facts arrived in more than one currency, in
          which case the backend counts the extras as unpriced rather than adding
          them to a total it would then have to mislabel. */}
      {cost.currencyConflicts?.length ? (
        <div className="rounded-lg border border-warning/40 bg-warning/10 p-3">
          <p className="text-sm text-text">
            {t('COST.CURRENCY_CONFLICT', { currencies: cost.currencyConflicts.join(', ') })}
          </p>
        </div>
      ) : null}

      <DataGrid controller={controller} />
    </div>
  );
}
