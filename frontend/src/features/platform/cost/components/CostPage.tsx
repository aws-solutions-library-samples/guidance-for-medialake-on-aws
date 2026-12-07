/**
 * CostPage — where the money went, across every domain.
 *
 * The epic that produced the cost pipeline could answer "what did this agent cost"
 * and "what did this pipeline execution cost", but not "which agent, pipeline or
 * prompt is costing me the most" — the cross-domain question it was built for. The
 * conformed query existed and had no consumer. This is that consumer.
 *
 * WHAT IT READS. The conformed, deduplicated export of every publishing domain's
 * cost facts, never a domain's operational store. Deduplication is on
 * `(fact_id, dimension)`, so a unit of work two domains both describe counts once.
 *
 * WHY THE WINDOW IS EXPLICIT AND BOUNDED. This is an Athena scan over the cold
 * tier, billed per byte. A default of "all of history" would make opening the page
 * expensive, so the range is a deliberate choice with a sane default and the
 * backend refuses an unbounded one.
 *
 * WHY UNPRICED FACTS SIT NEXT TO THE TOTAL. Consumption recorded with no rate
 * available is not free consumption. Folding it in as zero would report a discount
 * that never happened; leaving it out entirely would make the total look complete
 * when it is not. It is counted, shown, and never added.
 */

import { useMemo, useState } from 'react';

import { useI18n } from '@/i18n';
import { DataGrid, useDataGrid } from '@/shared/components/ui/data-grid';
import { Button, Select, SelectItem, Spinner } from '@/shared/components/ui/primitives';
import { formatCurrency, formatDate, formatNumber } from '@/shared/utils';

import { useCostReconciliation, useCrossDomainCost } from '../api';
import type { CostGroup, CostGroupBy } from '../types';
import { buildCostGroupColumns } from './cost-columns';
import { ReconciliationBanner } from './ReconciliationBanner';

/** Windows offered, in days back from today. */
const RANGE_DAYS = [7, 30, 90] as const;
type RangeDays = (typeof RANGE_DAYS)[number];

const RANGE_LABEL_KEYS: Record<RangeDays, string> = {
  7: 'COST.RANGE_7D',
  30: 'COST.RANGE_30D',
  90: 'COST.RANGE_90D',
};

const GROUP_BY_LABEL_KEYS: Record<CostGroupBy, string> = {
  domain: 'COST.GROUP_BY_DOMAIN',
  dimension: 'COST.GROUP_BY_DIMENSION',
};

/** ISO date `days` back from today, in UTC to match the stored `occurred_at`. */
/**
 * The inclusive start of a window `days` long that ENDS today.
 *
 * `days - 1`, because the end bound is exclusive-tomorrow: a 7-day window ending
 * today runs from 6 days ago through today, which is 7 UTC dates. Subtracting the
 * full `days` produced 8 — "Last 7 days" reported August 7 through August 14 and
 * quietly overstated every total by a day.
 */
function isoWindowStart(days: number): string {
  return isoDaysAgo(Math.max(days - 1, 0));
}

function isoDaysAgo(days: number): string {
  const date = new Date();
  date.setUTCDate(date.getUTCDate() - days);
  return date.toISOString().slice(0, 10);
}

/**
 * Display format for the window bounds.
 *
 * `timeZone: 'UTC'` is the load-bearing part. The bounds are UTC calendar dates,
 * so they must be read back in UTC or the displayed day drifts from the day the
 * API was actually queried for.
 */
const UTC_DATE_FORMAT: Intl.DateTimeFormatOptions = {
  year: 'numeric',
  month: 'short',
  day: 'numeric',
  timeZone: 'UTC',
};

/** Tomorrow, so today's partial spend is included in a half-open range. */
function isoExclusiveEnd(): string {
  const date = new Date();
  date.setUTCDate(date.getUTCDate() + 1);
  return date.toISOString().slice(0, 10);
}

export function CostPage() {
  const { t } = useI18n('settings');
  const [rangeDays, setRangeDays] = useState<RangeDays>(30);
  const [groupBy, setGroupBy] = useState<CostGroupBy>('domain');

  // Recomputed only when the range changes, so the query key stays stable across
  // renders instead of moving with the clock and refetching an Athena scan.
  const { from, to } = useMemo(
    () => ({ from: isoWindowStart(rangeDays), to: isoExclusiveEnd() }),
    [rangeDays]
  );

  const { data, isLoading, isError, error, refetch, isFetching } = useCrossDomainCost(
    from,
    to,
    groupBy
  );
  const { data: reconciliation, isLoading: reconciliationLoading } = useCostReconciliation();

  const currency = data?.currency ?? 'USD';
  const grid = useDataGrid<CostGroup>({
    gridId: `platform.cost.${groupBy}`,
    'aria-label': t('COST.TABLE_LABEL'),
    columns: buildCostGroupColumns(t, groupBy, currency),
    getRowId: (row) => row.label,
    data: data?.groups ?? [],
    // Search + per-column filters. Both default to OFF, so a grid has to ask.
    // The cost grid is where a reader arrives with a specific question ("what
    // did THIS tenant/service spend"), and it had no way to narrow the list at
    // all. The controller already supports both; only the opt-in was missing.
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

  return (
    <div className="flex flex-col gap-4 p-6">
      <div>
        <h1 className="text-xl font-semibold text-text">{t('COST.TITLE')}</h1>
        <p className="text-sm text-text-secondary">{t('COST.SUBTITLE')}</p>
      </div>

      <ReconciliationBanner reconciliation={reconciliation} isLoading={reconciliationLoading} />

      <div className="flex flex-wrap items-end gap-3">
        <Select
          items={RANGE_DAYS.map((days) => ({
            id: String(days),
            name: t(RANGE_LABEL_KEYS[days]),
          }))}
          selectedKey={String(rangeDays)}
          onSelectionChange={(key) => setRangeDays(Number(key) as RangeDays)}
          aria-label={t('COST.RANGE_LABEL')}
          data-testid="platform-cost-range"
        >
          {(item: { id: string; name: string }) => (
            <SelectItem id={item.id}>{item.name}</SelectItem>
          )}
        </Select>
        <Select
          items={(['domain', 'dimension'] as CostGroupBy[]).map((value) => ({
            id: value,
            name: t(GROUP_BY_LABEL_KEYS[value]),
          }))}
          selectedKey={groupBy}
          onSelectionChange={(key) => setGroupBy(key as CostGroupBy)}
          aria-label={t('COST.GROUP_BY_LABEL')}
          data-testid="platform-cost-groupby"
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

      {isLoading ? (
        <div className="flex justify-center py-12">
          <Spinner size="lg" />
        </div>
      ) : isError ? (
        <div className="flex flex-col items-start gap-3 py-4">
          <p className="text-sm text-text-secondary">{t('COST.LOAD_FAILED')}</p>
          {/* The backend's own message, which for this endpoint is usually
              actionable — an unbounded window, an unknown groupBy, or no
              configured publisher. Swallowing it would leave an operator guessing. */}
          {error instanceof Error && error.message ? (
            <p className="text-xs text-text-tertiary">{error.message}</p>
          ) : null}
          <Button size="sm" variant="secondary" onPress={() => void refetch()}>
            {t('COST.RETRY')}
          </Button>
        </div>
      ) : (
        <>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <div className="surface-backdrop bg-surface-bg rounded-lg p-3 border border-border">
              <p className="text-xs text-text-tertiary">{t('COST.TOTAL_THIS_TENANT')}</p>
              <p className="text-xl font-semibold text-text tabular-nums">
                {formatCurrency(data?.total ?? '0', currency)}
              </p>
            </div>
            <div className="surface-backdrop bg-surface-bg rounded-lg p-3 border border-border">
              <p className="text-xs text-text-tertiary">{t('COST.PRICED_FACTS')}</p>
              <p className="text-xl font-semibold text-text tabular-nums">
                {formatNumber(data?.pricedFacts ?? 0)}
              </p>
            </div>
            <div className="surface-backdrop bg-surface-bg rounded-lg p-3 border border-border">
              <p className="text-xs text-text-tertiary">{t('COST.UNPRICED_FACTS')}</p>
              <p
                className={`text-xl font-semibold tabular-nums ${
                  (data?.unpricedFacts ?? 0) > 0 ? 'text-warning' : 'text-text'
                }`}
              >
                {formatNumber(data?.unpricedFacts ?? 0)}
              </p>
            </div>
            <div className="surface-backdrop bg-surface-bg rounded-lg p-3 border border-border">
              <p className="text-xs text-text-tertiary">{t('COST.PUBLISHERS')}</p>
              <p className="text-xl font-semibold text-text tabular-nums">
                {formatNumber(data?.publishers?.length ?? 0)}
              </p>
            </div>
          </div>

          {/* The window actually applied, not the one requested — they are the same
              today, but echoing the backend's answer means a clamped or adjusted
              range is visible rather than assumed.

              Rendered in UTC on purpose, and not by default. ``from``/``to`` are
              ``yyyy-MM-dd`` UTC calendar dates, which ``new Date()`` parses as UTC
              midnight; formatting that instant in the browser's zone shows the
              PREVIOUS day for anyone west of Greenwich, so a caller in Los Angeles
              read "Jul 13" for a window the API was actually given as "2026-07-14"
              — while the sentence itself said "in UTC". The label and the value now
              agree, and they agree with the aggregate keys, which are UTC days. */}
          <p className="text-xs text-text-tertiary">
            {t('COST.WINDOW_NOTE', {
              from: formatDate(data?.from ?? from, UTC_DATE_FORMAT),
              to: formatDate(data?.to ?? to, UTC_DATE_FORMAT),
            })}
          </p>

          {(data?.unpricedFacts ?? 0) > 0 && (
            <div className="rounded-lg border border-warning/40 bg-warning/10 p-3">
              <p className="text-sm text-text">{t('COST.UNPRICED_WARNING')}</p>
            </div>
          )}

          <DataGrid controller={grid} />
        </>
      )}
    </div>
  );
}
