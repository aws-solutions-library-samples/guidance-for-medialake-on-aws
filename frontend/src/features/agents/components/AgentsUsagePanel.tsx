/**
 * AgentsUsagePanel — what the AGENTS DOMAIN is costing, and what it has been doing.
 *
 * The sibling of {@link AgentCostPanel}, one scope up. That panel answers "what
 * did this agent cost"; this answers "what is this domain costing, which agents
 * drive it, and what ran recently" — the question an operator opens the Agents
 * page to ask, and one that had no endpoint at all until `GET /agents/cost` and
 * `GET /agents/invocations/recent`. Approximating it from the per-agent routes
 * means one request per agent and a total that silently shrinks whenever an agent
 * is added but not iterated.
 *
 * The same three cost-UI honesty rules as the per-agent panel apply, because they
 * are the ways a spend screen lies rather than fails:
 *
 * 1. Amounts arrive as exact decimal STRINGS and are formatted, never
 *    accumulated. The backend totals in integer pico-dollars precisely so this
 *    figure is not a re-addition of rows in binary floating point.
 * 2. Unpriced consumption is its own number, never folded in and never hidden.
 *    Counting an unpriceable fact as zero reports a discount that did not happen.
 * 3. Money goes through `formatCurrency`, so a French UI reads "0,001234 $US".
 *
 * Agent IDs are resolved to names from the agent list the page already holds, so
 * the rollup reads "Interface Agent" rather than "ex2_dev_interface_agent"
 * without the aggregate endpoint having to join across records.
 */

import { useCallback, useMemo, useState } from 'react';

import { useQuery } from '@tanstack/react-query';

import { useI18n } from '@/i18n';
import { Button, Select, SelectItem, Spinner } from '@/shared/components/ui/primitives';
import {
  DataGrid,
  useDataGrid,
  useInfiniteListAdapter,
  type InfiniteListQueryLike,
} from '@/shared/components/ui/data-grid';
import { formatCurrency, formatNumber } from '@/shared/utils';

import { agentKeys, getDomainCost, listAgentNames } from '../api/agentsApi';
import type {
  AgentCostDimension,
  DomainCostAgentRow,
  InvocationRow,
  InvocationRecord,
} from '../types';
import { buildCostColumns, buildDomainAgentColumns } from './cost-columns';
import { InvocationTierNotice } from '@/shared/components/observability/InvocationTierNotice';
import { useAgentInvocationHistory } from '../hooks/useAgentInvocationHistory';
import { buildInvocationColumns } from './invocations-columns';

/**
 * Selectable windows, as day counts back from today.
 *
 * Presets rather than a free-form date picker: the backing store is the HOT tier
 * with a TTL, so most arbitrary ranges are simply empty, and offering them would
 * invite a reader to conclude the spend was zero. `0` means the whole hot window.
 */
const RANGE_DAYS = [0, 1, 7, 30] as const;
type RangeDays = (typeof RANGE_DAYS)[number];

const RANGE_LABEL_KEYS: Record<RangeDays, string> = {
  0: 'USAGE.RANGE_ALL',
  1: 'USAGE.RANGE_1D',
  7: 'USAGE.RANGE_7D',
  30: 'USAGE.RANGE_30D',
};

/** ISO date `days` before today, or undefined for the unbounded hot window. */
function isoDaysAgo(days: RangeDays): string | undefined {
  if (days === 0) return undefined;
  const date = new Date();
  date.setUTCDate(date.getUTCDate() - days);
  return date.toISOString().slice(0, 10);
}

/** Rows in the recent-invocation list. Part of the query key, so it cannot drift. */
const RECENT_INVOCATION_LIMIT = 50;

export function AgentsUsagePanel() {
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
    queryKey: [...agentKeys.all, 'domain-cost', rangeDays],
    queryFn: () => getDomainCost(from ? { from } : undefined),
    staleTime: 30 * 1000,
  });

  // The TIERED read. Three stores hold invocation history with different windows -
  // DynamoDB bounded by the TTL, OpenSearch by ISM, Iceberg unbounded - so which one
  // answered has to reach the UI, or an empty page is indistinguishable from an
  // out-of-window one and this panel under-reports history while looking correct.
  const {
    isLoading: invocationsLoading,
    isError: invocationsFailed,
    meta: invocationMeta,
    searchRecent,
    searchArchive,
    isEscalating,
    query: invocationQuery,
  } = useAgentInvocationHistory({
    limit: RECENT_INVOCATION_LIMIT,
    ...(from ? { from } : {}),
  });

  // Its OWN key, and it pages. Two separate bugs lived here: the key was
  // agentKeys.lists(), which the list tab does NOT use (that one carries the
  // search and status filters), so this never hit the cache it claimed to; and
  // listAgents() returns ONE page, clamped to 100 server-side, so on a larger
  // tenant every agent past the first page rendered as its raw id.
  const { data: nameById } = useQuery({
    queryKey: [...agentKeys.all, 'name-lookup'],
    queryFn: listAgentNames,
    staleTime: 60 * 1000,
  });

  // Names are resolved INTO the rows, not looked up by a closure handed to the
  // column builder: the grid memoizes columns, and the cost rollup resolves before
  // the agent list, so a captured closure would hold an empty map and every row
  // would show its raw id for the lifetime of the panel.
  const names = useMemo(() => nameById ?? new Map<string, string>(), [nameById]);

  const agentRows: DomainCostAgentRow[] = useMemo(
    () =>
      (cost?.agents ?? []).map((row) => ({
        ...row,
        // Falls back to the id rather than to a placeholder: an agent deleted after
        // it spent money still has to be attributable, and "Unknown" would erase who
        // spent it.
        agentName: names.get(row.agentId) || row.agentId || t('USAGE.UNATTRIBUTED'),
      })),
    [cost, names, t]
  );

  // Same treatment for the invocation list: it spans agents, so each row has to
  // say whose run it is, and the Agent column sorts on the resolved name.
  // The name join runs INSIDE the server adapter's memo rather than over `invocations`,
  // so the grid can stay in server mode and keep cursor paging. Deriving rows outside it
  // is what previously forced this grid into client mode and capped it at one page.
  const joinAgentNames = useCallback(
    (rows: InvocationRecord[]): InvocationRow[] =>
      rows.map((row) => ({ ...row, agentName: names.get(row.agentId) || row.agentId })),
    [names]
  );
  const invocationServer = useInfiniteListAdapter<InvocationRecord, InvocationRow>(
    invocationQuery as unknown as InfiniteListQueryLike<InvocationRecord>,
    { mapRows: joinAgentNames }
  );
  const invocationRows = invocationServer.rows;

  const currency = cost?.currency ?? 'USD';

  // Stable identities for both `columns` and `data`. An array rebuilt on every
  // render sends the grid into an endless render→new-identity→render cycle as soon
  // as sorting state changes — clicking a column header froze the tab outright
  // (renderer pegged at ~110% CPU). The rows above are memoized for the same
  // reason; these complete the set.
  const dimensionRows = useMemo(() => cost?.dimensions ?? [], [cost]);

  const agentColumns = useMemo(() => buildDomainAgentColumns(t, currency), [t, currency]);
  const dimensionColumns = useMemo(() => buildCostColumns(t, currency), [t, currency]);
  // Attribution on: this list spans every agent, unlike the per-agent monitoring
  // tab where the agent is already known.
  const invocationColumns = useMemo(
    () => buildInvocationColumns(t, { includeAttribution: true }),
    [t]
  );

  const agentGrid = useDataGrid<DomainCostAgentRow>({
    gridId: 'agents.usage.byAgent',
    'aria-label': t('USAGE.BY_AGENT'),
    columns: agentColumns,
    getRowId: (row) => row.agentId || 'unattributed',
    data: agentRows,
  });

  const dimensionGrid = useDataGrid<AgentCostDimension>({
    gridId: 'agents.usage.byDimension',
    'aria-label': t('USAGE.BY_DIMENSION'),
    columns: dimensionColumns,
    getRowId: (row) => row.dimension,
    data: dimensionRows,
  });

  const invocationGrid = useDataGrid<InvocationRow>({
    gridId: 'agents.usage.recentInvocations',
    'aria-label': t('USAGE.RECENT_INVOCATIONS'),
    columns: invocationColumns,
    getRowId: (row) => row.invocationId,
    server: invocationServer,
    // Paging comes from the cursor; sorting stays in the browser because the sortable
    // columns here include a DERIVED one (the agent's name, joined client-side) that no
    // backend sort could order.
    features: { sorting: true, clientShaping: true },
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
        <p className="text-sm text-text-secondary">{t('USAGE.LOAD_FAILED')}</p>
        <Button size="sm" variant="secondary" onPress={() => void refetch()}>
          {t('USAGE.RETRY')}
        </Button>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-6 flex-1 overflow-y-auto">
      <div className="flex items-end justify-between gap-3 flex-wrap">
        <div>
          <h2 className="text-base font-semibold text-text">{t('USAGE.TITLE')}</h2>
          <p className="text-sm text-text-secondary">{t('USAGE.DESCRIPTION')}</p>
        </div>
        <div className="flex items-end gap-3">
          <Select
            items={RANGE_DAYS.map((days) => ({
              id: String(days),
              name: t(RANGE_LABEL_KEYS[days]),
            }))}
            selectedKey={String(rangeDays)}
            onSelectionChange={(key) => setRangeDays(Number(key) as RangeDays)}
            aria-label={t('USAGE.RANGE_LABEL')}
            data-testid="agents-usage-range-select"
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
            {isFetching ? t('USAGE.REFRESHING') : t('USAGE.REFRESH')}
          </Button>
        </div>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <div className="surface-backdrop bg-surface-bg rounded-lg p-3 border border-border">
          <p className="text-xs text-text-tertiary">{t('USAGE.TOTAL')}</p>
          <p className="text-xl font-semibold text-text tabular-nums">
            {formatCurrency(cost.total, currency)}
          </p>
        </div>
        <div className="surface-backdrop bg-surface-bg rounded-lg p-3 border border-border">
          <p className="text-xs text-text-tertiary">{t('USAGE.AGENTS_WITH_SPEND')}</p>
          <p className="text-xl font-semibold text-text tabular-nums">
            {formatNumber(cost.agentCount)}
          </p>
        </div>
        <div className="surface-backdrop bg-surface-bg rounded-lg p-3 border border-border">
          <p className="text-xs text-text-tertiary">{t('USAGE.FACT_COUNT')}</p>
          <p className="text-xl font-semibold text-text tabular-nums">
            {formatNumber(cost.factCount)}
          </p>
        </div>
        <div className="surface-backdrop bg-surface-bg rounded-lg p-3 border border-border">
          <p className="text-xs text-text-tertiary">{t('USAGE.UNPRICED')}</p>
          <p
            className={`text-xl font-semibold tabular-nums ${
              cost.unpricedCount > 0 ? 'text-warning' : 'text-text'
            }`}
          >
            {formatNumber(cost.unpricedCount)}
          </p>
        </div>
      </div>

      {/* Stated, not implied: a hot-window figure read as a lifetime total is the
          most likely way this screen gets misunderstood. */}
      <p className="text-xs text-text-tertiary">{t('USAGE.WINDOW_NOTE')}</p>

      {cost.unpricedCount > 0 && (
        <div className="rounded-lg border border-warning/40 bg-warning/10 p-3">
          <p className="text-sm text-text">{t('USAGE.UNPRICED_WARNING')}</p>
        </div>
      )}

      {cost.currencyConflicts?.length ? (
        <div className="rounded-lg border border-warning/40 bg-warning/10 p-3">
          <p className="text-sm text-text">
            {t('USAGE.CURRENCY_CONFLICT', { currencies: cost.currencyConflicts.join(', ') })}
          </p>
        </div>
      ) : null}

      <section className="space-y-3">
        <div>
          <h3 className="text-base font-semibold text-text">{t('USAGE.BY_AGENT')}</h3>
          <p className="text-sm text-text-secondary">{t('USAGE.BY_AGENT_DESC')}</p>
        </div>
        {agentRows.length === 0 ? (
          <p className="text-sm text-text-secondary py-2">{t('USAGE.NO_SPEND')}</p>
        ) : (
          <DataGrid controller={agentGrid} />
        )}
      </section>

      <section className="space-y-3">
        <div>
          <h3 className="text-base font-semibold text-text">{t('USAGE.BY_DIMENSION')}</h3>
          <p className="text-sm text-text-secondary">{t('USAGE.BY_DIMENSION_DESC')}</p>
        </div>
        {cost.dimensions.length === 0 ? (
          <p className="text-sm text-text-secondary py-2">{t('USAGE.NO_SPEND')}</p>
        ) : (
          <DataGrid controller={dimensionGrid} />
        )}
      </section>

      <section className="space-y-3">
        <div>
          <h3 className="text-base font-semibold text-text">{t('USAGE.RECENT_INVOCATIONS')}</h3>
          <p className="text-sm text-text-secondary">{t('USAGE.RECENT_INVOCATIONS_DESC')}</p>
        </div>
        {invocationsLoading ? (
          <div className="flex justify-center py-8">
            <Spinner size="md" />
          </div>
        ) : invocationsFailed ? (
          // A failed fetch is NOT an empty list. Both used to render
          // "no invocations", so an outage on this endpoint read as "this tenant
          // has run nothing" — the most reassuring possible way to show a
          // breakage, on the panel someone opens to check that runs are happening.
          <p className="text-sm text-danger py-2" role="alert">
            {t('USAGE.INVOCATIONS_FAILED')}
          </p>
        ) : (
          <>
            {/* Always rendered, not only when empty: rows from the archive are correct but
                NOT live, and presenting them identically to instant rows hides that a
                different system answered - which matters to anyone reasoning about
                freshness or wondering why the page took seconds. */}
            <InvocationTierNotice
              meta={invocationMeta}
              hasRows={invocationRows.length > 0}
              keyPrefix="INVOCATIONS.TIER"
              namespace="agents"
              onSearchRecent={searchRecent}
              onSearchArchive={searchArchive}
              isSearching={isEscalating}
            />
            {invocationRows.length > 0 ? <DataGrid controller={invocationGrid} /> : null}
          </>
        )}
      </section>
    </div>
  );
}
