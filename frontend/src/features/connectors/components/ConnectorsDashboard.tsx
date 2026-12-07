/**
 * ConnectorsDashboard Component
 *
 * Dashboard summary with stat cards and the queue activity trend chart.
 * Every value is a real signal: stats derive from live connector data and
 * the trend chart renders the aggregate `messagesReceived` CloudWatch series from
 * the metrics summary endpoint — an empty series shows a distinct no-data state,
 * never fabricated numbers.
 */

import { useMemo } from 'react';
import { Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { Server, ListOrdered, AlertTriangle, ArrowUpCircle } from 'lucide-react';
import clsx from 'clsx';
import { useConnectorsMetrics } from '../api';
import type { Connector, MetricDatapoint } from '../types';

interface StatCardProps {
  icon: React.ReactNode;
  label: string;
  value: number;
  iconColorClass: string;
}

function StatCard({ icon, label, value, iconColorClass }: StatCardProps) {
  return (
    <Surface variant="card" className="p-4 flex items-center gap-3">
      <div
        className={clsx(
          'w-10 h-10 rounded-lg flex items-center justify-center shrink-0',
          iconColorClass
        )}
      >
        {icon}
      </div>
      <div className="min-w-0">
        <p className="text-xs text-text-secondary truncate">{label}</p>
        <p className="text-2xl font-bold text-text">{value}</p>
      </div>
    </Surface>
  );
}

const CHART_HEIGHT = 120;
/** Top padding inside the plot so the max-value gridline is not clipped. */
const CHART_TOP_PAD = 16;
/**
 * The aggregate series charted as "queue activity": objects ENQUEUED for
 * ingestion (arrival-side `messagesSent`). Falls back to the drain-side
 * `messagesReceived` for responses from older backends that do not serve the
 * arrival series yet.
 */
const ACTIVITY_METRICS = ['messagesSent', 'messagesReceived'] as const;

/** Reduce an hourly 7d series to one summed bucket per day, labeled by date.
 *
 * Zero-fills every day in [windowStart, windowEnd]: CloudWatch omits periods
 * with no data entirely, so a week with traffic on only two days would
 * otherwise collapse to a two-point line with no context (found on the live
 * visual pass — it read as "the chart shows nothing"). Quiet days are real
 * zeros, not fabricated data.
 */
function toDailyBuckets(
  datapoints: MetricDatapoint[],
  windowStart: string | undefined,
  windowEnd: string | undefined
): { day: string; value: number }[] {
  const sums = new Map<string, number>();

  // Seed the full day range with zeros so quiet days still chart.
  if (windowStart && windowEnd) {
    const cursor = new Date(windowStart);
    const end = new Date(windowEnd);
    while (cursor <= end) {
      sums.set(cursor.toISOString().slice(0, 10), 0);
      cursor.setUTCDate(cursor.getUTCDate() + 1);
    }
  }

  for (const dp of datapoints) {
    const key = new Date(dp.t).toISOString().slice(0, 10);
    sums.set(key, (sums.get(key) ?? 0) + dp.v);
  }

  return [...sums.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([key, value]) => ({
      // Real calendar date (e.g. "Sep 1"), not a bare weekday — a weekday
      // label is ambiguous across the window boundary of a 7-8 day range.
      day: new Date(`${key}T00:00:00Z`).toLocaleDateString(undefined, {
        month: 'short',
        day: 'numeric',
        timeZone: 'UTC',
      }),
      value,
    }));
}

/** Round up to a "nice" axis maximum (1/2/5 × 10^n) so ticks are clean numbers. */
function niceCeil(v: number): number {
  if (v <= 0) return 1;
  const exp = Math.floor(Math.log10(v));
  const base = 10 ** exp;
  const mantissa = v / base;
  const nice = mantissa <= 1 ? 1 : mantissa <= 2 ? 2 : mantissa <= 5 ? 5 : 10;
  return nice * base;
}

const compactFormat = new Intl.NumberFormat(undefined, {
  notation: 'compact',
  maximumFractionDigits: 1,
});

function MiniAreaChart() {
  const { t } = useI18n('settings');
  const { data, isLoading } = useConnectorsMetrics('7d');

  const buckets = useMemo(() => {
    // Arrival-side activity preferred; drain-side as legacy fallback.
    const series = ACTIVITY_METRICS.map((key) => data?.series?.find((s) => s.metric === key)).find(
      (s) => s !== undefined
    );
    return series ? toDailyBuckets(series.datapoints, data?.startTime, data?.endTime) : [];
  }, [data]);

  // An empty series renders a distinct dashed no-data state — never fake data,
  // never coalesced to a fabricated trend. (Loading renders the same quiet state.)
  if (isLoading || buckets.length < 2) {
    return (
      <div
        className="w-full h-28 mt-1 rounded-lg border border-dashed border-border flex items-center justify-center"
        role="img"
        aria-label={t('CONNECTORS.DASHBOARD.QUEUE_ACTIVITY')}
      >
        <span className="text-xs text-text-secondary">
          {t('CONNECTORS.DASHBOARD.NO_ACTIVITY_DATA')}
        </span>
      </div>
    );
  }

  // Scale against a "nice" ceiling so the y gridlines land on real, round
  // quantities (the axis measures actual counts, not a normalized spike).
  const axisMax = niceCeil(Math.max(...buckets.map((b) => b.value)));
  const yFor = (value: number) => CHART_HEIGHT - (value / axisMax) * (CHART_HEIGHT - CHART_TOP_PAD);
  const points = buckets.map((b, i) => ({
    x: (i / (buckets.length - 1)) * 100,
    y: yFor(b.value),
  }));

  const linePath = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x},${p.y}`).join(' ');
  const areaPath = `${linePath} L100,${CHART_HEIGHT} L0,${CHART_HEIGHT} Z`;

  // Y gridlines/ticks at 0, half, and the nice max — real values.
  const ticks = [axisMax, axisMax / 2, 0];
  // Thin crowded x labels ("Sep 1" is wider than a weekday): every slot keeps
  // its flex position, but only alternating labels render past 7 buckets.
  const showLabel = (i: number) => buckets.length <= 7 || i % 2 === 0 || i === buckets.length - 1;

  return (
    <div className="w-full" role="img" aria-label={t('CONNECTORS.DASHBOARD.QUEUE_ACTIVITY')}>
      <div className="flex gap-1.5">
        {/* Y axis: real quantities, aligned to the gridlines below. */}
        <div className="relative h-28 w-9 shrink-0" aria-hidden="true">
          {ticks.map((tick) => (
            <span
              key={tick}
              className="absolute right-0 text-[10px] leading-none text-text-secondary tabular-nums"
              style={{
                top: `${(yFor(tick) / CHART_HEIGHT) * 100}%`,
                transform: 'translateY(-50%)',
              }}
            >
              {compactFormat.format(tick)}
            </span>
          ))}
        </div>
        <div className="flex-1 min-w-0">
          <svg
            viewBox={`0 0 100 ${CHART_HEIGHT}`}
            preserveAspectRatio="none"
            className="w-full h-28"
          >
            <defs>
              <linearGradient id="queueGradient" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="var(--color-primary)" stopOpacity="0.3" />
                <stop offset="100%" stopColor="var(--color-primary)" stopOpacity="0.02" />
              </linearGradient>
            </defs>
            {ticks.map((tick) => (
              <line
                key={tick}
                x1="0"
                x2="100"
                y1={yFor(tick)}
                y2={yFor(tick)}
                stroke="var(--color-border)"
                strokeWidth="1"
                strokeDasharray={tick === 0 ? undefined : '3 3'}
                vectorEffect="non-scaling-stroke"
                opacity="0.6"
              />
            ))}
            <path d={areaPath} fill="url(#queueGradient)" />
            <path
              d={linePath}
              fill="none"
              stroke="var(--color-primary)"
              strokeWidth="1.5"
              vectorEffect="non-scaling-stroke"
            />
            {points.map((p, i) => (
              <circle
                key={`${buckets[i].day}-${i}`}
                cx={p.x}
                cy={p.y}
                r="2"
                fill="var(--color-primary)"
                className="opacity-60"
              >
                {/* Native SVG hover tooltip: date + exact count. */}
                <title>{`${buckets[i].day}: ${Math.round(buckets[i].value).toLocaleString()}`}</title>
              </circle>
            ))}
          </svg>
          <div className="flex justify-between px-1 mt-1">
            {buckets.map((b, i) => (
              <span
                key={`${b.day}-${i}`}
                className="text-[10px] text-text-secondary whitespace-nowrap"
              >
                {showLabel(i) ? b.day : ''}
              </span>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

export interface ConnectorsDashboardProps {
  connectors: Connector[];
  criticalAlerts?: number;
  updatesAvailable?: number;
}

export function ConnectorsDashboard({
  connectors,
  criticalAlerts = 0,
  updatesAvailable = 0,
}: ConnectorsDashboardProps) {
  const { t } = useI18n('settings');

  // Live ingestion backlog, not total-ever-ingested (objectCount): sampled
  // queueStats first, list-enriched buffered count before the first sample.
  const totalInQueue = useMemo(
    () =>
      connectors.reduce(
        (sum, c) => sum + (c.queueStats?.queueDepth ?? c.bufferedEventCount ?? 0),
        0
      ),
    [connectors]
  );

  return (
    <div
      className="grid grid-cols-1 xl:grid-cols-3 gap-4"
      role="region"
      aria-label={t('CONNECTORS.DASHBOARD.TOTAL_CONNECTORS')}
    >
      {/* Left: Stat cards */}
      <div className="xl:col-span-2 grid grid-cols-2 lg:grid-cols-4 gap-3">
        <StatCard
          icon={<Server className="w-5 h-5" />}
          label={t('CONNECTORS.DASHBOARD.TOTAL_CONNECTORS')}
          value={connectors.length}
          iconColorClass="bg-primary/20 text-primary"
        />
        <StatCard
          icon={<ListOrdered className="w-5 h-5" />}
          label={t('CONNECTORS.DASHBOARD.OBJECTS_IN_QUEUE')}
          value={totalInQueue}
          iconColorClass="bg-secondary/20 text-secondary"
        />
        <StatCard
          icon={<AlertTriangle className="w-5 h-5" />}
          label={t('CONNECTORS.DASHBOARD.CRITICAL_ALERTS')}
          value={criticalAlerts}
          iconColorClass="bg-danger/20 text-danger"
        />
        <StatCard
          icon={<ArrowUpCircle className="w-5 h-5" />}
          label={t('CONNECTORS.DASHBOARD.UPDATES_AVAILABLE')}
          value={updatesAvailable}
          iconColorClass="bg-accent/20 text-accent"
        />
      </div>

      {/* Right: Chart */}
      <Surface variant="card" className="p-4">
        <div className="flex items-center justify-between mb-2">
          <p className="text-sm font-medium text-text">
            {t('CONNECTORS.DASHBOARD.QUEUE_ACTIVITY')}
          </p>
          <span className="text-xs text-text-secondary">
            {t('CONNECTORS.DASHBOARD.LAST_7_DAYS')}
          </span>
        </div>
        <MiniAreaChart />
      </Surface>
    </div>
  );
}
