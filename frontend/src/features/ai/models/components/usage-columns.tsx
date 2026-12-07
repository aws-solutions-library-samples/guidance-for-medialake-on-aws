/**
 * Model usage tables — data-grid column definitions.
 *
 * Two grids, both on the central DataGrid so they sort: "which caller drove the
 * spend" and "what did each month cost". Both are questions a reader answers by
 * ordering, which is exactly what a table should do rather than leaving it to the
 * eye.
 *
 * Money arrives as an exact decimal STRING and is formatted, never parsed and
 * re-added — the backend already totalled it in integer picos. Where a column
 * needs to SORT on the value, it parses for the comparator only, because sorting
 * the rendered text would rank "$9" above "$10".
 */

import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import { Chip } from '@/shared/components/ui/primitives';
import { formatCurrency, formatNumber } from '@/shared/utils';
import { formatDate, formatDateTime, formatTimestampFull } from '@/shared/utils/format';
import type { CostByPeriod, ModelInvocationRecord, UsageByCaller, UsageByModel } from '../types';
import { totalTokens } from '../utils/usage';
import { UsageCell } from './UsageCell';
import { modelDisplayName, providerTypeLabel } from '../utils/providerTypeLabel';

type TFn = (key: string, options?: Record<string, unknown>) => string;

/**
 * A "yyyy-MM" aggregate key as a localised month — "August 2026" / "août 2026".
 *
 * Parsed as UTC (`-01T00:00:00Z`) rather than `new Date('2026-08-01')`, which a
 * browser reads as LOCAL midnight: west of UTC that lands on 31 July and the cell
 * would name the wrong month. The period is a UTC aggregate, so it is read as one.
 *
 * Returns the key unchanged for anything that is not a well-formed period, so a
 * malformed aggregate shows the raw value rather than "Invalid Date" — the key is
 * still useful to whoever has to chase it.
 */
export function formatPeriodLabel(period: string): string {
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(period)) return period;
  const label = formatDate(`${period}-01T00:00:00Z`, {
    year: 'numeric',
    month: 'long',
    timeZone: 'UTC',
  });
  return label || period;
}

/** Matches the backend's explicit bucket for calls that claimed no caller. */
export const UNATTRIBUTED_CALLER = 'unattributed';

/**
 * Readable titles for callers that are UI actions rather than services.
 *
 * Deliberately tiny. A real service id — `agents-runtime`, `workflow-engine` — is
 * shown verbatim because that id is the meaningful identifier and titling it would
 * put a name of our invention in front of what was actually recorded. `/models/test`
 * is different: it is not another service calling in, it is this screen's own Test
 * control, and "models-service-test" is an implementation detail of that.
 */
export const KNOWN_CALLER_LABELS: Readonly<Record<string, string>> = {
  'models-service-test': 'Models Service - Test',
};

/** Numeric value of a decimal-string amount, for sorting only. */
function amountValue(amount: string | null): number {
  if (amount === null) return -1; // unpriced sorts below a genuine zero
  return Number.parseFloat(amount) || 0;
}

export function buildCallerColumns(t: TFn): DataGridColumnDef<UsageByCaller>[] {
  return [
    {
      id: 'sourceService',
      accessorKey: 'sourceService',
      header: t('AI_MODELS.USAGE.CALLER'),
      cell: ({ row }) => {
        const caller = row.original.sourceService;
        // A friendly label for the synthetic bucket and for the services that are
        // part of this platform; the raw service name otherwise, since an id we do
        // not recognize IS the meaningful identifier and inventing a title for it
        // would hide which caller was actually recorded.
        const label =
          caller === UNATTRIBUTED_CALLER
            ? t('AI_MODELS.USAGE.UNATTRIBUTED')
            : (KNOWN_CALLER_LABELS[caller] ?? caller);
        return (
          <span className="block truncate text-text" title={caller}>
            {label}
          </span>
        );
      },
    },
    {
      id: 'invocationCount',
      accessorKey: 'invocationCount',
      header: t('AI_MODELS.USAGE.INVOCATIONS'),
      meta: { align: 'right' },
      cell: ({ row }) => (
        <span className="tabular-nums text-text">{formatNumber(row.original.invocationCount)}</span>
      ),
    },
    {
      id: 'usage',
      // Sorted on tokens, which is the only unit every text model shares. The CELL
      // shows whichever units were measured, because a media row has none.
      accessorFn: (row) => totalTokens(row.usage),
      header: t('AI_MODELS.USAGE.TH_USAGE'),
      meta: { align: 'right' },
      cell: ({ row }) => <UsageCell usage={row.original.usage} />,
    },
    {
      id: 'unpricedCount',
      accessorFn: (row) => row.unpricedCount ?? 0,
      header: t('AI_MODELS.USAGE.UNPRICED_HEADER'),
      meta: { align: 'right' },
      cell: ({ row }) => {
        const unpriced = row.original.unpricedCount ?? 0;
        // Warning-toned only when non-zero. A column of zeros in alert colour
        // trains a reader to ignore it, which is the opposite of the point.
        return (
          <span className={`tabular-nums ${unpriced > 0 ? 'text-warning' : 'text-text-tertiary'}`}>
            {formatNumber(unpriced)}
          </span>
        );
      },
    },
    {
      id: 'totalCost',
      accessorFn: (row) => amountValue(row.totalCost),
      header: t('AI_MODELS.USAGE.COST'),
      meta: { align: 'right' },
      cell: ({ row }) => (
        <span className="tabular-nums text-text">
          {/* null is unpriced, not free — "$0.0000" would claim the caller cost
              nothing, which is a different and false statement. */}
          {row.original.totalCost === null
            ? t('AI_MODELS.USAGE.UNPRICED')
            : formatCurrency(row.original.totalCost, row.original.currency)}
        </span>
      ),
    },
  ];
}

/**
 * "Which model did the spending" — the breakdown the API has always returned in
 * `byModel` and the tab never rendered.
 *
 * Model id is the row identity and stays raw: it is what a reader pastes into a
 * pricing table or a support question. Provider is separate so the grid can be
 * ordered by vendor, which is how a bill is usually questioned.
 */
export function buildModelColumns(t: TFn): DataGridColumnDef<UsageByModel>[] {
  return [
    {
      id: 'modelId',
      accessorKey: 'modelId',
      header: t('AI_MODELS.USAGE.TH_MODEL'),
      cell: ({ row }) => (
        // Full id in a tooltip: these ids are long and differ at the tail
        // (…-v1:0 vs …-v2:0), so a bare truncation makes distinct models look
        // identical.
        <span className="block truncate text-text" title={row.original.modelId}>
          {modelDisplayName(row.original.modelId, row.original.provider)}
        </span>
      ),
    },
    {
      id: 'provider',
      accessorKey: 'provider',
      header: t('AI_MODELS.USAGE.TH_PROVIDER'),
      cell: ({ row }) => (
        <span className="block truncate text-text">
          {providerTypeLabel(t, row.original.provider)}
        </span>
      ),
    },
    {
      // The model the alias actually resolved to.
      //
      // Its own column because MODEL above is the REFERENCE the caller named — an
      // alias — and one alias can resolve to several targets: re-pointed over
      // time, or fanned out by rule_based routing. Showing only the alias made
      // two different models from two different providers read as one row, and
      // the rate that produced the cost belongs to this id, not to the alias.
      id: 'providerModelId',
      accessorKey: 'providerModelId',
      header: t('AI_MODELS.USAGE.TH_RESOLVED_MODEL'),
      cell: ({ row }) => (
        // Secondary/technical styling: the friendly reference leads, this
        // qualifies it. Full value in a tooltip because these ids differ at the
        // tail (…-v1:0 vs …-v2:0) and a bare truncation hides that.
        <span
          className="block truncate font-mono text-xs text-text-secondary"
          title={row.original.providerModelId}
        >
          {row.original.providerModelId ?? '—'}
        </span>
      ),
    },
    {
      id: 'invocationCount',
      accessorKey: 'invocationCount',
      header: t('AI_MODELS.USAGE.INVOCATIONS'),
      meta: { align: 'right' },
      cell: ({ row }) => (
        <span className="tabular-nums text-text">{formatNumber(row.original.invocationCount)}</span>
      ),
    },
    {
      id: 'usage',
      // Sorted on tokens, which is the only unit every text model shares. The CELL
      // shows whichever units were measured, because a media row has none.
      accessorFn: (row) => totalTokens(row.usage),
      header: t('AI_MODELS.USAGE.TH_USAGE'),
      meta: { align: 'right' },
      cell: ({ row }) => <UsageCell usage={row.original.usage} />,
    },
    {
      id: 'unpricedCount',
      accessorFn: (row) => row.unpricedCount ?? 0,
      header: t('AI_MODELS.USAGE.UNPRICED_HEADER'),
      meta: { align: 'right' },
      cell: ({ row }) => {
        const unpriced = row.original.unpricedCount ?? 0;
        // Warning-toned only when non-zero, same reasoning as the caller grid: a
        // column of zeros in alert colour teaches the reader to ignore it.
        return (
          <span className={`tabular-nums ${unpriced > 0 ? 'text-warning' : 'text-text-tertiary'}`}>
            {formatNumber(unpriced)}
          </span>
        );
      },
    },
    {
      id: 'totalCost',
      accessorFn: (row) => amountValue(row.totalCost),
      header: t('AI_MODELS.USAGE.COST'),
      meta: { align: 'right' },
      cell: ({ row }) => (
        <span className="tabular-nums text-text">
          {/* null is unpriced, not free. */}
          {row.original.totalCost === null
            ? t('AI_MODELS.USAGE.UNPRICED')
            : formatCurrency(row.original.totalCost, row.original.currency)}
        </span>
      ),
    },
  ];
}

/**
 * The raw call list: "what did we just run, and did it work".
 *
 * Deliberately shows model, caller, status and cost per row — the four things
 * someone correlates when a total looks wrong. Sorting is enabled on all of them
 * because the reason for opening this list is usually "show me the failures" or
 * "show me the expensive ones".
 */
export function buildInvocationColumns(t: TFn): DataGridColumnDef<ModelInvocationRecord>[] {
  return [
    {
      id: 'executedAt',
      accessorKey: 'executedAt',
      header: t('AI_MODELS.USAGE.TH_WHEN'),
      // ISO strings sort correctly as text, so the accessor stays the raw value
      // and only the CELL is localised.
      cell: ({ row }) => (
        <span
          className="tabular-nums text-text"
          title={formatTimestampFull(row.original.executedAt)}
        >
          {formatDateTime(row.original.executedAt)}
        </span>
      ),
    },
    {
      id: 'modelId',
      accessorKey: 'modelId',
      header: t('AI_MODELS.USAGE.TH_MODEL'),
      cell: ({ row }) => (
        <span className="block truncate text-text" title={row.original.providerModelId}>
          {row.original.modelId}
        </span>
      ),
    },
    {
      // Was a tooltip on the cell above, which meant the actual model could only
      // be discovered by hovering — and not at all on a touch device.
      id: 'providerModelId',
      accessorKey: 'providerModelId',
      header: t('AI_MODELS.USAGE.TH_RESOLVED_MODEL'),
      cell: ({ row }) => (
        <span
          className="block truncate font-mono text-xs text-text-secondary"
          title={row.original.providerModelId}
        >
          {row.original.providerModelId ?? '—'}
        </span>
      ),
    },
    {
      id: 'sourceService',
      // Sorts on the same label the reader sees, with unattributed rows grouped
      // together rather than scattered by an empty string.
      accessorFn: (row) => row.sourceService || UNATTRIBUTED_CALLER,
      header: t('AI_MODELS.USAGE.CALLER'),
      cell: ({ row }) => (
        <span className="block truncate text-text">
          {row.original.sourceService || t('AI_MODELS.USAGE.UNATTRIBUTED')}
        </span>
      ),
    },
    {
      id: 'status',
      accessorKey: 'status',
      header: t('AI_MODELS.USAGE.TH_STATUS'),
      cell: ({ row }) => {
        // The API now reports the CONFORMED vocabulary on every tier - SUCCEEDED / FAILED /
        // CANCELLED / IN_PROGRESS - so a bare equality against 'success' fails on all of
        // them and renders every row as a failure. That is exactly what it did: 200
        // succeeded invocations all showed "Failed".
        //
        // The domain's older lowercase spellings are still accepted, because this grid is
        // also fed by callers that have not moved, and silently mislabelling their rows is
        // the failure this replaces.
        const raw = String(row.original.status ?? '').toLowerCase();
        const ok = raw === 'succeeded' || raw === 'success';
        const pending = raw === 'in_progress' || raw === 'running';
        return (
          <Chip variant={ok ? 'success' : pending ? 'warning' : 'danger'} size="sm">
            {/* Localised label, raw errorCode in the tooltip: the code is what a
                log search needs, the label is what a reader needs. */}
            <span title={row.original.errorCode ?? undefined}>
              {ok
                ? t('AI_MODELS.USAGE.STATUS_SUCCESS')
                : pending
                  ? t('AI_MODELS.USAGE.STATUS_IN_PROGRESS')
                  : t('AI_MODELS.USAGE.STATUS_ERROR')}
            </span>
          </Chip>
        );
      },
    },
    {
      id: 'usage',
      accessorFn: (row) => totalTokens(row.usage),
      header: t('AI_MODELS.USAGE.TH_USAGE'),
      meta: { align: 'right' },
      // Renders the units the invocation actually billed on. The bespoke
      // tokens-then-audio special case this replaces covered one media unit of the
      // twelve, so an image, video or rerank row still printed a bare "0".
      cell: ({ row }) => <UsageCell usage={row.original.usage} />,
    },
    {
      id: 'latencyMs',
      accessorKey: 'latencyMs',
      header: t('AI_MODELS.USAGE.TH_LATENCY'),
      meta: { align: 'right' },
      cell: ({ row }) => (
        <span className="tabular-nums text-text-secondary">
          {t('AI_MODELS.USAGE.MS', { value: formatNumber(row.original.latencyMs) })}
        </span>
      ),
    },
    {
      id: 'totalCost',
      // -1 for unpriced so it sorts below a genuine zero, same convention as the
      // aggregate grids.
      accessorFn: (row) => (row.totalCost === null ? -1 : row.totalCost),
      header: t('AI_MODELS.USAGE.COST'),
      meta: { align: 'right' },
      cell: ({ row }) => (
        <span className="tabular-nums text-text">
          {row.original.totalCost === null ? (
            // The reason in the tooltip, so "unpriced" is explainable rather than
            // just an absence.
            <span title={row.original.unpricedReason}>{t('AI_MODELS.USAGE.UNPRICED')}</span>
          ) : (
            formatCurrency(String(row.original.totalCost), row.original.currency)
          )}
        </span>
      ),
    },
  ];
}

export function buildPeriodColumns(t: TFn): DataGridColumnDef<CostByPeriod>[] {
  return [
    {
      id: 'period',
      accessorKey: 'period',
      header: t('AI_MODELS.USAGE.PERIOD'),
      // Sorts on the raw "yyyy-MM" accessor, displays the localised month.
      //
      // Both halves matter. The key sorts chronologically as text, and the
      // localised label does NOT — "août" before "décembre" before "janvier" is
      // alphabetical, not chronological — so sorting had to stay on the key.
      //
      // And the key stays reachable on `title`, because it is the aggregate's
      // identity: it is what a support question names and what an Athena
      // cross-check is keyed by. Same pattern as the cross-domain screen's
      // namespaces — friendly name visible, raw identifier on hover.
      cell: ({ row }) => (
        <span className="tabular-nums text-text" title={row.original.period}>
          {formatPeriodLabel(row.original.period)}
        </span>
      ),
    },
    {
      id: 'invocationCount',
      accessorKey: 'invocationCount',
      header: t('AI_MODELS.USAGE.INVOCATIONS'),
      meta: { align: 'right' },
      cell: ({ row }) => (
        <span className="tabular-nums text-text">{formatNumber(row.original.invocationCount)}</span>
      ),
    },
    {
      id: 'totalCost',
      accessorFn: (row) => amountValue(row.totalCost),
      header: t('AI_MODELS.USAGE.COST'),
      meta: { align: 'right' },
      cell: ({ row }) => (
        <span className="tabular-nums text-text">
          {formatCurrency(row.original.totalCost, row.original.currency)}
        </span>
      ),
    },
  ];
}
