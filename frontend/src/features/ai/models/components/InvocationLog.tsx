/**
 * InvocationLog — usage summary (rolling) + durable monthly spend.
 *
 * Money arrives from the backend as an exact decimal STRING and is only ever
 * formatted, never parsed and re-added: the backend accumulates in integer
 * pico-dollars precisely because summing USD floats compounds error into the
 * figure a customer is billed against.
 *
 * Both tables are on the central DataGrid, so "which caller drove the spend" and
 * "which month cost the most" are answerable by sorting rather than by eye.
 */

import { useMemo } from 'react';
import { Spinner, Surface } from '@/shared/components/ui/primitives';
import {
  DataGrid,
  useDataGrid,
  useInfiniteListAdapter,
  type InfiniteListQueryLike,
} from '@/shared/components/ui/data-grid';
import { useI18n } from '@/i18n';
import { formatCurrency, formatNumber } from '@/shared/utils';
import { totalTokens } from '../utils/usage';
import { useUsageSummary, useCostAggregates } from '../api';
import { useInvocationHistory } from '../api/invocationHistoryHooks';
import { InvocationTierNotice } from './InvocationTierNotice';
import type { CostByPeriod, ModelInvocationRecord, UsageByCaller, UsageByModel } from '../types';
import {
  buildCallerColumns,
  buildInvocationColumns,
  buildModelColumns,
  buildPeriodColumns,
} from './usage-columns';

/**
 * Translate a rate-source identifier, falling back to the raw value.
 *
 * The fallback matters: a source this UI has no label for should still be named
 * rather than rendered as blank or "Unknown", because the whole point of showing
 * provenance is telling the reader where a number came from.
 */
function sourceLabel(source: string, t: (key: string) => string): string {
  const key = `AI_MODELS.USAGE.RATE_SOURCE.${source.toUpperCase().replace(/[^A-Z0-9]/g, '_')}`;
  const label = t(key);
  return label === key ? source : label;
}

export function InvocationLog() {
  const { t } = useI18n('workflows');
  const { data: usage, isLoading } = useUsageSummary();
  const { data: cost, isLoading: costLoading } = useCostAggregates('month');
  // The TIERED read, not the old flat one. The list is served by stores with different
  // windows, and which one answered has to reach the UI or an empty page is
  // indistinguishable from an out-of-window one.
  const {
    isLoading: invocationsLoading,
    meta: invocationMeta,
    searchArchive,
    isEscalating,
    query: invocationQuery,
  } = useInvocationHistory();
  const summary = usage?.summary;
  // Tolerates a backend that predates the breakdown rather than crashing on it.
  //
  // Memoized, not just defaulted: `?? []` allocates a NEW array on every render,
  // and an unstable `data` identity sends the grid into an endless
  // render→new-identity→render cycle the moment sorting state changes. Clicking a
  // column header froze the tab (renderer pegged at ~110% CPU) until these were
  // stabilised. The Users grid is the reference for this shape.
  const callers = useMemo(() => usage?.byCaller ?? [], [usage]);
  const models = useMemo(() => usage?.byModel ?? [], [usage]);
  const unpricedCount = summary?.unpricedCount ?? 0;
  const pricingSources = summary?.pricingSources ?? [];

  // UTC "yyyy-MM" matches the backend aggregate period keys.
  const currentMonth = new Date().toISOString().slice(0, 7);
  const months = useMemo(() => cost?.byPeriod ?? [], [cost]);
  const thisMonth = months.find((p) => p.period === currentMonth);
  const currency = summary?.currency ?? 'USD';

  // Server mode rather than `data`: the grid then owns paging, and its LoadMore already
  // renders a fetching spinner and an inline retry on a failed page — all of which a
  // per-view button reimplemented worse.
  const invocationServer = useInfiniteListAdapter<ModelInvocationRecord>(
    invocationQuery as unknown as InfiniteListQueryLike<ModelInvocationRecord>
  );
  const invocationRows = invocationServer.rows;
  // Twelve months is the table's window; sliced once rather than per render so the
  // grid keeps a stable `data` identity.
  const recentMonths = useMemo(() => months.slice(0, 12), [months]);

  const callerColumns = useMemo(() => buildCallerColumns(t), [t]);
  const modelColumns = useMemo(() => buildModelColumns(t), [t]);
  const invocationColumns = useMemo(() => buildInvocationColumns(t), [t]);
  const periodColumns = useMemo(() => buildPeriodColumns(t), [t]);

  const callerGrid = useDataGrid<UsageByCaller>({
    gridId: 'models.usage.byCaller',
    'aria-label': t('AI_MODELS.USAGE.BY_CALLER'),
    columns: callerColumns,
    getRowId: (row) => row.sourceService,
    data: callers,
    // Search + per-column filters. Both default to OFF in `DataGridFeatures`, so a
    // grid has to ask. Same opt-in, and the same reason, as `CostPage` and
    // `AgentCostPanel`: a reader arrives at a cost table with a specific question
    // ("what did THIS caller spend"), and there was no way to narrow the list at all.
    features: {
      globalFilter: true,
      columnFilters: true,
      // Rows arrive by cursor, but search and filters keep working over what has loaded —
      // this is the longest list on the page and finding one row is the point. Scoped to
      // loaded rows, which the tier notice already frames.
      clientShaping: true,
    },
  });

  const modelGrid = useDataGrid<UsageByModel>({
    gridId: 'models.usage.byModel',
    'aria-label': t('AI_MODELS.USAGE.BY_MODEL'),
    columns: modelColumns,
    // Composite, matching how the API now groups these rows: one alias can resolve
    // to several targets, so `modelId` alone is no longer unique. When it was,
    // React saw duplicate keys and silently rendered only the first — the split
    // rows were computed correctly and then dropped before reaching the screen.
    getRowId: (row) => `${row.modelId}|${row.provider}|${row.providerModelId ?? ''}`,
    data: models,
    // Same question as byCaller, asked of a model instead of a caller.
    features: {
      globalFilter: true,
      columnFilters: true,
    },
  });

  const invocationGrid = useDataGrid<ModelInvocationRecord>({
    gridId: 'models.usage.recentInvocations',
    'aria-label': t('AI_MODELS.USAGE.RECENT_INVOCATIONS'),
    columns: invocationColumns,
    getRowId: (row) => row.invocationId,
    server: invocationServer,
    // The longest list on the page by some distance — one row per invocation — so
    // this is where "find the one I mean" matters most.
    features: {
      globalFilter: true,
      columnFilters: true,
    },
  });

  const periodGrid = useDataGrid<CostByPeriod>({
    gridId: 'models.usage.byPeriod',
    'aria-label': t('AI_MODELS.USAGE.MONTHLY_SPEND'),
    columns: periodColumns,
    getRowId: (row) => row.period,
    data: recentMonths,
    // Search only, no per-column filters. This table is at most TWELVE rows, one per
    // month, so a reader typing "2026" or a month name is plausible while per-column
    // filter controls over a short two-column table are more chrome than data — and
    // its natural order is chronological rather than something to narrow.
    features: {
      globalFilter: true,
    },
  });

  if (isLoading) {
    return (
      <div className="flex justify-center py-12">
        <Spinner size="lg" />
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div className="space-y-4">
        <p className="text-text-secondary">{t('AI_MODELS.USAGE.DESCRIPTION')}</p>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          <Surface variant="card">
            <Surface.Body>
              <p className="text-sm text-text-secondary">
                {t('AI_MODELS.USAGE.TOTAL_INVOCATIONS')}
              </p>
              <p className="text-2xl font-semibold text-text tabular-nums">
                {formatNumber(summary?.invocationCount) || '0'}
              </p>
            </Surface.Body>
          </Surface>
          <Surface variant="card">
            <Surface.Body>
              <p className="text-sm text-text-secondary">{t('AI_MODELS.USAGE.TOTAL_TOKENS')}</p>
              <p className="text-2xl font-semibold text-text tabular-nums">
                {formatNumber(totalTokens(summary?.usage))}
              </p>
            </Surface.Body>
          </Surface>
          <Surface variant="card">
            <Surface.Body>
              <p className="text-sm text-text-secondary">{t('AI_MODELS.USAGE.TOTAL_COST')}</p>
              <p className="text-2xl font-semibold text-text tabular-nums">
                {/* Unpriced is stated, not shown as zero: "$0.0000" would claim
                    the usage was free rather than unrated. */}
                {summary?.totalCost == null
                  ? t('AI_MODELS.USAGE.UNPRICED')
                  : formatCurrency(summary.totalCost, currency)}
              </p>
              {/* A partially-priced window is the dangerous case: `totalCost` is
                  non-null and looks complete while omitting whatever could not be
                  rated. Saying how many are missing turns an understated total
                  into a qualified one. */}
              {unpricedCount > 0 && (
                <p className="text-xs text-warning mt-1">
                  {t('AI_MODELS.USAGE.UNPRICED_COUNT', { count: unpricedCount })}
                </p>
              )}
            </Surface.Body>
          </Surface>
        </div>

        {/* Provenance. A cost figure that cannot be traced to the rate that
            produced it is not auditable, and `curated` specifically means an
            operator override was used in place of the published AWS rate — the
            one case worth a reader's attention. */}
        {pricingSources.length > 0 && (
          <p className="text-xs text-text-tertiary">
            {t('AI_MODELS.USAGE.RATE_SOURCES')}{' '}
            {pricingSources
              .map((entry) =>
                t('AI_MODELS.USAGE.RATE_SOURCE_ENTRY', {
                  source: sourceLabel(entry.source, t),
                  count: entry.invocations,
                })
              )
              .join(' · ')}
          </p>
        )}
      </div>

      {/* Which caller drove the spend. `sourceService` is persisted on every
          invocation and, until this panel, was never read back — the platform
          recorded who spent the money and could not answer the question. */}
      <div className="space-y-4">
        <div>
          <h3 className="text-base font-semibold text-text">{t('AI_MODELS.USAGE.BY_MODEL')}</h3>
          <p className="text-sm text-text-secondary">{t('AI_MODELS.USAGE.BY_MODEL_DESC')}</p>
        </div>

        {models.length === 0 ? (
          <p className="text-sm text-text-secondary py-2">{t('AI_MODELS.USAGE.NO_MODELS')}</p>
        ) : (
          <DataGrid controller={modelGrid} />
        )}
      </div>

      <div className="space-y-4">
        <div>
          <h3 className="text-base font-semibold text-text">{t('AI_MODELS.USAGE.BY_CALLER')}</h3>
          <p className="text-sm text-text-secondary">{t('AI_MODELS.USAGE.BY_CALLER_DESC')}</p>
        </div>

        {callers.length === 0 ? (
          <p className="text-sm text-text-secondary py-2">{t('AI_MODELS.USAGE.NO_CALLERS')}</p>
        ) : (
          <DataGrid controller={callerGrid} />
        )}
      </div>

      {/* Durable monthly spend (never-expiring aggregates) */}
      <div className="space-y-4">
        <div>
          <h3 className="text-base font-semibold text-text">
            {t('AI_MODELS.USAGE.MONTHLY_SPEND')}
          </h3>
          <p className="text-sm text-text-secondary">{t('AI_MODELS.USAGE.MONTHLY_SPEND_DESC')}</p>
        </div>

        {costLoading ? (
          <div className="flex justify-center py-8">
            <Spinner size="md" />
          </div>
        ) : months.length === 0 ? (
          <p className="text-sm text-text-secondary py-2">{t('AI_MODELS.USAGE.NO_SPEND')}</p>
        ) : (
          <>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <Surface variant="card">
                <Surface.Body>
                  <p className="text-sm text-text-secondary">{t('AI_MODELS.USAGE.THIS_MONTH')}</p>
                  <p className="text-2xl font-semibold text-text tabular-nums">
                    {formatCurrency(thisMonth?.totalCost ?? '0', thisMonth?.currency ?? currency)}
                  </p>
                </Surface.Body>
              </Surface>
              <Surface variant="card">
                <Surface.Body>
                  <p className="text-sm text-text-secondary">{t('AI_MODELS.USAGE.ALL_TIME')}</p>
                  <p className="text-2xl font-semibold text-text tabular-nums">
                    {formatCurrency(
                      // Optional on `summary` too, not just on `cost`. The
                      // enclosing branch only proves `cost` is defined and
                      // `byPeriod` is non-empty; a response carrying periods
                      // without a summary would throw here and unmount the whole
                      // tab. `CostResponse` declares summary required, so this is
                      // defensive — but it is the same tolerance this file already
                      // applies to a backend that predates a field.
                      cost?.summary?.totalCost ?? '0',
                      cost?.summary?.currency ?? currency
                    )}
                  </p>
                </Surface.Body>
              </Surface>
            </div>

            <DataGrid controller={periodGrid} />
          </>
        )}
      </div>

      {/* The rows behind every number above. Last because it is the drill-down:
          a reader arrives at a total first and comes here to explain it. */}
      <div className="space-y-4">
        <div>
          <h3 className="text-base font-semibold text-text">
            {t('AI_MODELS.USAGE.RECENT_INVOCATIONS')}
          </h3>
          <p className="text-sm text-text-secondary">
            {t('AI_MODELS.USAGE.RECENT_INVOCATIONS_DESC')}
          </p>
        </div>

        {invocationsLoading ? (
          <div className="flex justify-center py-6">
            <Spinner />
          </div>
        ) : (
          <>
            {/* Always rendered, not only when empty: rows served from the archive are
                correct but NOT live, and presenting them identically to recent rows hides
                that a different system answered. */}
            <InvocationTierNotice
              meta={invocationMeta}
              hasRows={invocationRows.length > 0}
              onSearchArchive={searchArchive}
              isSearchingArchive={isEscalating}
            />
            {invocationRows.length > 0 ? <DataGrid controller={invocationGrid} /> : null}
          </>
        )}
      </div>
    </div>
  );
}
