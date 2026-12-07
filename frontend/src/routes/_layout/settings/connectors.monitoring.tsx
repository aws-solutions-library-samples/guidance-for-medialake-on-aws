/**
 * Connector Monitoring Page
 *
 * Aggregate SQS + Lambda CloudWatch metrics across all of the tenant's
 * connectors, plus a per-connector backlog sparkline grid. Hydrated from a
 * single `useConnectorsMetrics` call.
 *
 * Route: /settings/connectors/monitoring
 */

import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Surface, Spinner } from '@/shared/components/ui/primitives';
import { ArrowLeft, Activity, AlertTriangle, ListOrdered, Server, Timer } from 'lucide-react';
import clsx from 'clsx';
import { useConnectorsMetrics } from '@/features/connectors/api';
import { Sparkline, TimeSeriesChart, type ChartSeries } from '@/shared/components/charts';
import type { MetricSeries, MetricWindow } from '@/features/connectors/types';

export const Route = createFileRoute('/_layout/settings/connectors/monitoring')({
  component: ConnectorMonitoringPage,
});

const WINDOWS: MetricWindow[] = ['1h', '6h', '24h', '7d', '30d'];

function findSeries(series: MetricSeries[] | undefined, key: string): MetricSeries | undefined {
  return series?.find((s) => s.metric === key);
}

function lastValue(series?: MetricSeries): number {
  if (!series || series.datapoints.length === 0) return 0;
  return series.datapoints[series.datapoints.length - 1].v;
}

function sumValues(series?: MetricSeries): number {
  return series ? series.datapoints.reduce((acc, d) => acc + d.v, 0) : 0;
}

interface StatTileProps {
  icon: React.ReactNode;
  label: string;
  value: number;
  /** Optional pre-formatted display (e.g. a duration); falls back to the numeric value. */
  displayValue?: string;
  danger?: boolean;
}

function StatTile({ icon, label, value, displayValue, danger }: StatTileProps) {
  return (
    <Surface variant="card" className="p-4 flex items-center gap-3">
      <div
        className={clsx(
          'w-10 h-10 rounded-lg flex items-center justify-center shrink-0',
          danger ? 'bg-danger/20 text-danger' : 'bg-primary/20 text-primary'
        )}
      >
        {icon}
      </div>
      <div className="min-w-0">
        <p className="text-xs text-text-secondary truncate">{label}</p>
        <p className={clsx('text-2xl font-bold', danger ? 'text-danger' : 'text-text')}>
          {displayValue ?? value.toLocaleString()}
        </p>
      </div>
    </Surface>
  );
}

/** Format a duration in seconds as a compact human string (e.g. 0, 45s, 12m, 3h). */
function formatDuration(seconds: number): string {
  if (seconds <= 0) return '0';
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}m`;
  return `${Math.round(seconds / 3600)}h`;
}

function ConnectorMonitoringPage() {
  const { t } = useI18n(['settings', 'common']);
  const navigate = useNavigate();
  const [window, setWindow] = useState<MetricWindow>('24h');

  const { data, isLoading } = useConnectorsMetrics(window);

  const aggregate = data?.series ?? [];
  const connectors = data?.connectors ?? [];

  const backlog = findSeries(aggregate, 'queueBacklog');
  const sent = findSeries(aggregate, 'messagesSent');
  const received = findSeries(aggregate, 'messagesReceived');
  const invocations = findSeries(aggregate, 'invocations');
  const dlq = findSeries(aggregate, 'dlqDepth');
  const dlqAge = findSeries(aggregate, 'dlqOldestAge');
  const errors = findSeries(aggregate, 'errors');

  // Map connector API metric series into the shared chart shape. Activity
  // signals lead the chart — arrival-side objects queued (messagesSent) first,
  // then drain-side receives + Worker invocations. On a healthy fast-draining
  // system backlog/DLQ/errors are all legitimately 0, so charting only failure
  // signals rendered real traffic as a dead-flat line (found on the live
  // visual pass). Invocations also capture SYNC traffic, which never passes
  // through the ingestion queue (S3 Batch Operations invokes the Worker
  // directly).
  const chartSeries: ChartSeries[] = [sent, received, invocations, backlog, dlq, errors]
    .filter((s): s is MetricSeries => Boolean(s))
    .map((s) => ({ id: s.metric, label: s.label, datapoints: s.datapoints }));

  const isLongWindow = window === '7d' || window === '30d';
  const formatTime = (ms: number) =>
    new Date(ms).toLocaleString(
      undefined,
      isLongWindow ? { month: 'short', day: 'numeric' } : { hour: '2-digit', minute: '2-digit' }
    );
  const formatValue = (v: number) => Math.round(v).toLocaleString();

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div className="flex items-center gap-3">
          <Button
            isIconOnly
            variant="ghost"
            onPress={() => navigate({ to: '/settings/connectors' })}
            aria-label={t('CONNECTORS.MONITORING.BACK')}
            className="h-9 w-9"
          >
            <ArrowLeft className="w-4 h-4" />
          </Button>
          <div>
            <h1 className="text-2xl font-bold text-text">{t('CONNECTORS.MONITORING.TITLE')}</h1>
            <p className="text-sm text-text-secondary mt-1">{t('CONNECTORS.MONITORING.DESC')}</p>
          </div>
        </div>

        {/* Time-window selector */}
        <div
          role="group"
          aria-label={t('CONNECTORS.MONITORING.WINDOW_LABEL')}
          className="flex items-center gap-1 rounded-lg border border-border p-1"
        >
          {WINDOWS.map((w) => (
            <Button
              key={w}
              size="sm"
              variant="ghost"
              onPress={() => setWindow(w)}
              className={clsx(
                'min-w-10',
                w === window ? 'bg-primary text-text-on-primary' : 'text-text-secondary'
              )}
            >
              {w}
            </Button>
          ))}
        </div>
      </div>

      {isLoading && (
        <div className="flex items-center justify-center py-16">
          <Spinner size="lg" />
        </div>
      )}

      {!isLoading && (
        <>
          {/* Aggregate stat tiles */}
          <div className="grid grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-4">
            {/* Worker invocations over the window — captures BOTH realtime and
                sync traffic (sync bypasses the ingestion queue entirely, so
                queue counters alone under-report real activity). */}
            <StatTile
              icon={<Activity className="w-5 h-5" />}
              label={t('CONNECTORS.MONITORING.STAT_ACTIVITY')}
              value={Math.round(sumValues(invocations))}
            />
            <StatTile
              icon={<ListOrdered className="w-5 h-5" />}
              label={t('CONNECTORS.MONITORING.STAT_BACKLOG')}
              value={Math.round(lastValue(backlog))}
            />
            <StatTile
              icon={<Timer className="w-5 h-5" />}
              label={t('CONNECTORS.MONITORING.STAT_DLQ_AGE')}
              value={Math.round(lastValue(dlqAge))}
              displayValue={formatDuration(lastValue(dlqAge))}
              danger={lastValue(dlqAge) > 0}
            />
            <StatTile
              icon={<AlertTriangle className="w-5 h-5" />}
              label={t('CONNECTORS.MONITORING.STAT_DLQ')}
              value={Math.round(lastValue(dlq))}
              danger={lastValue(dlq) > 0}
            />
            <StatTile
              icon={<AlertTriangle className="w-5 h-5" />}
              label={t('CONNECTORS.MONITORING.STAT_ERRORS')}
              value={Math.round(sumValues(errors))}
              danger={sumValues(errors) > 0}
            />
            <StatTile
              icon={<Server className="w-5 h-5" />}
              label={t('CONNECTORS.MONITORING.STAT_CONNECTORS')}
              value={connectors.length}
            />
          </div>

          {/* Aggregate time-series */}
          <Surface variant="card" className="p-4">
            <div className="flex items-center gap-2 mb-3">
              <Activity className="w-4 h-4 text-primary" />
              <h2 className="text-sm font-medium text-text">
                {t('CONNECTORS.MONITORING.AGGREGATE_TITLE')}
              </h2>
            </div>
            <TimeSeriesChart
              series={chartSeries}
              ariaLabel={t('CONNECTORS.MONITORING.CHART_ARIA')}
              emptyLabel={t('CONNECTORS.MONITORING.EMPTY_CHART')}
              colors={[
                'var(--color-primary)',
                'var(--color-secondary)',
                'var(--color-accent)',
                'var(--color-success)',
                'var(--color-warning)',
                'var(--color-danger)',
              ]}
              formatTime={formatTime}
              formatValue={formatValue}
            />
          </Surface>

          {/* Per-connector backlog sparklines */}
          <div>
            <h2 className="text-sm font-medium text-text mb-3">
              {t('CONNECTORS.MONITORING.PER_CONNECTOR_TITLE')}
            </h2>
            {connectors.length === 0 ? (
              <p className="text-sm text-text-secondary">
                {t('CONNECTORS.MONITORING.EMPTY_CONNECTORS')}
              </p>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
                {connectors.map((c) => {
                  const connectorBacklog = findSeries(c.series, 'queueBacklog');
                  // Sparkline the ACTIVITY trend (invocations cover realtime +
                  // sync); a backlog sparkline is a flat zero line on any
                  // healthy fast-draining connector.
                  const connectorActivity =
                    findSeries(c.series, 'invocations') ?? findSeries(c.series, 'messagesReceived');
                  const name = c.connectorName || c.connectorId;
                  return (
                    <button
                      key={c.connectorId}
                      type="button"
                      onClick={() =>
                        navigate({
                          to: '/settings/connectors/$connectorId',
                          params: { connectorId: c.connectorId },
                        })
                      }
                      className="text-left rounded-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                    >
                      <Surface
                        variant="card"
                        className="p-4 hover:border-primary/40 transition-colors"
                      >
                        <div className="flex items-center justify-between mb-2 gap-2">
                          <span className="text-sm font-medium text-text truncate">{name}</span>
                          <span className="text-xs text-text-secondary shrink-0">
                            {t('CONNECTORS.MONITORING.BACKLOG_BADGE', {
                              count: Math.round(lastValue(connectorBacklog)),
                            })}
                          </span>
                        </div>
                        <div className="h-12">
                          <Sparkline
                            data={connectorActivity?.datapoints ?? []}
                            height={48}
                            ariaLabel={t('CONNECTORS.MONITORING.SPARKLINE_ARIA', { name })}
                          />
                        </div>
                      </Surface>
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
