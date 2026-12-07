/**
 * The stats a live-source connector's sources and metrics say, for its Overview cards
 * and Sources columns. Everything here is read from what the backend served; a value the
 * backend did not serve is `null`, never a zero, so a card can be left out rather than
 * claim a measurement.
 */

import type { ConnectorSource, MetricSeries } from '../../types';

export interface SourceStats {
  /** The largest head lag among the open sources (seconds), or `null` when none says one. */
  maxHeadLagSeconds: number | null;
  /** The longest run of failed observations among the sources, or `null` when none says. */
  maxFailureCount: number | null;
}

function maxOf(values: Array<number | null | undefined>): number | null {
  const known = values.filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
  return known.length === 0 ? null : Math.max(...known);
}

export function sourceStats(sources: readonly ConnectorSource[]): SourceStats {
  return {
    maxHeadLagSeconds: maxOf(sources.map((s) => s.headLagSeconds)),
    maxFailureCount: maxOf(sources.map((s) => s.failureCount)),
  };
}

/** The sum of a served series over its window, or `null` when the series is not served. */
export function seriesTotal(series: readonly MetricSeries[] | undefined, metric: string) {
  const found = series?.find((s) => s.metric === metric);
  if (!found) return null;
  return found.datapoints.reduce((sum, point) => sum + point.v, 0);
}

export type DurationUnit = 'SECONDS' | 'MINUTES' | 'HOURS' | 'DAYS';

/** A duration in seconds as a value and the unit to name it in (`s`, `min`, `h`, `d`). */
export function durationParts(seconds: number): { value: string; unit: DurationUnit } {
  const abs = Math.abs(seconds);
  if (abs < 60) return { value: seconds.toFixed(abs < 10 ? 1 : 0), unit: 'SECONDS' };
  if (abs < 3600) return { value: String(Math.round(seconds / 60)), unit: 'MINUTES' };
  if (abs < 86400) return { value: (seconds / 3600).toFixed(1), unit: 'HOURS' };
  return { value: (seconds / 86400).toFixed(1), unit: 'DAYS' };
}
