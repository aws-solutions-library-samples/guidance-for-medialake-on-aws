/**
 * MetricPanel — the supporting charts, brushed to the same window as the timeline.
 *
 * Invocations and errors are plotted together on purpose. An error count alone
 * cannot distinguish a regression from a traffic spike, and that is the first
 * question asked of any error graph — so the denominator belongs on the same axes as
 * the numerator rather than one panel away.
 */

import { useMemo } from 'react';
import { useI18n } from '@/i18n';
import {
  TimeSeriesChart,
  seriesColor,
  type ChartSeries,
  type TimelineMarker,
} from '@/shared/components/charts';
import { Surface } from '@/shared/components/ui/primitives';
import { formatMilliseconds } from '@/shared/utils/format';
import type { MetricSeries } from '../types';
import { usePageBrush, type BrushHandler } from './timeBrushContext';

export interface MetricPanelProps {
  title: string;
  series: MetricSeries[];
  /** Only these metric keys are plotted, in this order. */
  metrics: string[];
  /** Milliseconds render as `1.2s`; counts render plainly. */
  unit?: 'count' | 'milliseconds';
  height?: number;
  /** Optional deploy/alarm annotations overlaid on the plot. */
  markers?: TimelineMarker[];
  /** Drag-to-zoom. Defaults to the page's handler from `TimeBrushContext`. */
  onBrush?: BrushHandler;
}

export function MetricPanel({
  title,
  series,
  metrics,
  unit = 'count',
  height = 180,
  markers,
  onBrush,
}: MetricPanelProps) {
  const { t } = useI18n('settings');
  const pageBrush = usePageBrush();

  const chartSeries = useMemo<ChartSeries[]>(
    () =>
      metrics
        .map((metric) => series.find((candidate) => candidate.metric === metric))
        .filter((candidate): candidate is MetricSeries => candidate !== undefined)
        .map((candidate) => ({
          id: candidate.metric,
          label: candidate.label,
          datapoints: candidate.datapoints,
          color: candidate.color,
        })),
    [series, metrics]
  );

  return (
    <Surface variant="card">
      <Surface.Header>
        <h3 className="text-sm font-medium text-text">{title}</h3>
      </Surface.Header>
      <Surface.Body>
        <TimeSeriesChart
          series={chartSeries}
          height={height}
          ariaLabel={title}
          emptyLabel={t('PLATFORM_OBSERVABILITY.METRICS.EMPTY')}
          formatValue={unit === 'milliseconds' ? formatMilliseconds : undefined}
          markers={markers}
          onBrush={onBrush ?? pageBrush}
        />
        {/* A legend, because the chart draws two lines and colour alone does not say
            which is which. Swatches come from the same palette resolver the chart
            uses — a re-implemented ternary here silently desynchronised from the
            plotted colours the moment a third series appeared. */}
        <ul className="mt-2 flex flex-wrap gap-3 text-xs text-text-secondary">
          {chartSeries.map((entry, index) => (
            <li key={entry.id} className="flex items-center gap-1.5">
              <span
                aria-hidden="true"
                className="inline-block h-2 w-2 rounded-full"
                style={{ backgroundColor: seriesColor(index, entry.color) }}
              />
              {entry.label}
            </li>
          ))}
        </ul>
      </Surface.Body>
    </Surface>
  );
}
