/**
 * SyncFailures: a sync's failed objects at any scale.
 *
 * Counts by reason and by top-level prefix come first, each with Retry these;
 * Retry all, Retry these and the run's progress go through a background run that
 * pages through every failed object. The object list opens on demand (first 200),
 * with Retry per object.
 */
import { useState } from 'react';
import { Button, Spinner } from '@/shared/components/ui/primitives';
import { PermissionGate } from '@/authorization';
import { useI18n } from '@/i18n';
import { useRetrySyncFailures, useSyncFailureSummary, useSyncFailures } from '../api';

export interface SyncFailuresProps {
  connectorId: string;
  jobId: string;
  /** The sync's error count; nothing is fetched or shown when it is 0. */
  errorCount: number;
}

const fmt = (n: number) => n.toLocaleString('en-US');

export function SyncFailures({ connectorId, jobId, errorCount }: SyncFailuresProps) {
  const { t } = useI18n(['settings', 'common']);
  const [open, setOpen] = useState(false);
  const { data: summary } = useSyncFailureSummary(connectorId, jobId, errorCount > 0);
  const { data: page, isLoading } = useSyncFailures(connectorId, jobId, errorCount > 0 && open);
  const retry = useRetrySyncFailures(connectorId, jobId);

  if (errorCount <= 0) return null;
  const run = summary?.run ?? null;
  const running = run?.status === 'running';
  if (summary && summary.total === 0 && !running) return null;
  const failed = summary?.byStatus?.failed ?? 0;
  const busy = running || retry.isPending;

  const breakdown = (
    testId: string,
    rows: Array<{
      label: string;
      display: string;
      count: number;
      failed: number;
      target: { reason?: string; prefix?: string };
      aria: string;
    }>
  ) => (
    <table className="w-full text-xs" data-testid={testId}>
      <tbody>
        {rows.map((r) => (
          <tr key={r.label} className="border-t border-border/30">
            <td className="p-1.5 text-text break-all">{r.display}</td>
            <td className="p-1.5 text-right font-mono text-text">{fmt(r.count)}</td>
            <td className="p-1.5 text-right">
              <PermissionGate action="sync" subject="Connector">
                <button
                  type="button"
                  aria-label={r.aria}
                  disabled={r.failed === 0 || busy}
                  onClick={() => retry.mutate(r.target)}
                  className="text-primary hover:underline disabled:opacity-40 disabled:no-underline"
                >
                  {t('CONNECTORS.SYNC_FAILURES.RETRY_THESE')}
                </button>
              </PermissionGate>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <div className="space-y-3" data-testid="sync-failures">
      <div className="flex flex-wrap items-center gap-2">
        <p className="text-xs font-semibold text-text">
          {t('CONNECTORS.SYNC_FAILURES.TITLE', { count: fmt(summary?.total ?? errorCount) })}
        </p>
        {summary && (
          <span className="text-xs text-text-secondary">
            {t('CONNECTORS.SYNC_FAILURES.COUNTS', {
              failed: fmt(failed),
              retrying: fmt(summary.byStatus?.retrying ?? 0),
            })}
            {!summary.complete && ` ${t('CONNECTORS.SYNC_FAILURES.PARTIAL')}`}
          </span>
        )}
        <PermissionGate action="sync" subject="Connector">
          <Button
            size="sm"
            variant="secondary"
            isDisabled={failed === 0 || busy}
            isPending={retry.isPending}
            onPress={() => retry.mutate({})}
          >
            {t('CONNECTORS.SYNC_FAILURES.RETRY_ALL')}
          </Button>
        </PermissionGate>
      </div>

      {run && (
        <div
          data-testid="retry-run"
          className="rounded-md bg-surface p-2 text-xs text-text-secondary"
        >
          {t(`CONNECTORS.SYNC_FAILURES.RUN_${run.status.toUpperCase()}`, {
            queued: fmt(run.queued),
            scanned: fmt(run.scanned),
          })}
          {(run.reason || run.prefix) &&
            ` (${[run.reason, run.prefix].filter(Boolean).join(', ')})`}
          {run.error && <span className="text-status-error-text"> {run.error}</span>}
        </div>
      )}
      {retry.isError && (
        <p className="text-xs text-status-error-text">
          {(retry.error as Error)?.message || t('CONNECTORS.SYNC_FAILURES.RETRY_FAILED')}
        </p>
      )}

      {summary && (
        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <p className="text-xs text-text-secondary pb-1">
              {t('CONNECTORS.SYNC_FAILURES.BY_REASON')}
            </p>
            {breakdown(
              'failures-by-reason',
              summary.byReason.map((r) => ({
                label: r.reason,
                display: r.reason,
                count: r.count,
                failed: r.failed,
                target: { reason: r.reason },
                aria: t('CONNECTORS.SYNC_FAILURES.RETRY_REASON', { reason: r.reason }),
              }))
            )}
          </div>
          <div>
            <p className="text-xs text-text-secondary pb-1">
              {t('CONNECTORS.SYNC_FAILURES.BY_PREFIX')}
            </p>
            {breakdown(
              'failures-by-prefix',
              summary.byPrefix.map((p) => ({
                label: p.prefix || '(root)',
                display: p.prefix || t('CONNECTORS.SYNC_FAILURES.ROOT'),
                count: p.count,
                failed: p.failed,
                target: p.prefix ? { prefix: p.prefix } : {},
                aria: t('CONNECTORS.SYNC_FAILURES.RETRY_PREFIX', { prefix: p.prefix || '/' }),
              }))
            )}
          </div>
        </div>
      )}

      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="text-xs text-primary hover:underline"
      >
        {open
          ? t('CONNECTORS.SYNC_FAILURES.HIDE_OBJECTS')
          : t('CONNECTORS.SYNC_FAILURES.SHOW_OBJECTS')}
      </button>
      {open &&
        (isLoading ? (
          <Spinner size="sm" />
        ) : (
          <div className="max-h-64 overflow-auto rounded-md border border-border/40">
            <table className="w-full text-xs">
              <thead className="sticky top-0 bg-surface">
                <tr className="text-left text-text-secondary">
                  <th className="p-2 font-medium">{t('CONNECTORS.SYNC_FAILURES.KEY')}</th>
                  <th className="p-2 font-medium">{t('CONNECTORS.SYNC_FAILURES.REASON')}</th>
                  <th className="p-2 font-medium">{t('CONNECTORS.SYNC_FAILURES.ATTEMPTS')}</th>
                  <th className="p-2 font-medium">{t('CONNECTORS.DETAIL.STATUS')}</th>
                  <th className="p-2" />
                </tr>
              </thead>
              <tbody>
                {(page?.items ?? []).map((f) => (
                  <tr
                    key={f.key}
                    className="border-t border-border/30"
                    data-testid={`failure-${f.key}`}
                  >
                    <td className="p-2 font-mono break-all text-text">{f.key}</td>
                    <td className="p-2 text-text-secondary">{f.reason}</td>
                    <td className="p-2 text-text">{f.attempts}</td>
                    <td className="p-2 text-text-secondary">
                      {t(`CONNECTORS.SYNC_FAILURES.STATUS_${f.status.toUpperCase()}`)}
                    </td>
                    <td className="p-2 text-right">
                      <PermissionGate action="sync" subject="Connector">
                        <button
                          type="button"
                          aria-label={t('CONNECTORS.SYNC_FAILURES.RETRY_ONE', { key: f.key })}
                          disabled={f.status !== 'failed' || retry.isPending}
                          onClick={() => retry.mutate({ keys: [f.key] })}
                          className="text-primary hover:underline disabled:opacity-40 disabled:no-underline"
                        >
                          {t('CONNECTORS.SYNC_FAILURES.RETRY')}
                        </button>
                      </PermissionGate>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
    </div>
  );
}
