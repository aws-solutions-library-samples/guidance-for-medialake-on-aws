/**
 * Pure tone/value helpers for the Debug Console.
 *
 * Kept out of the component files so fast-refresh stays component-only.
 */

import type { MetricSeries } from '../../types';

export type OutcomeTone = 'success' | 'danger' | 'warning' | 'neutral' | 'info';

/** Map any trace/invocation outcome or step status to a tone. */
export function outcomeTone(value: string): OutcomeTone {
  switch (value) {
    case 'registered':
    case 'ingested':
    case 'ok':
      return 'success';
    case 'failed':
      return 'danger';
    case 'pending':
      return 'warning';
    case 'duplicate_review':
      return 'info';
    default:
      // no_op, skipped, not_an_asset_by_design, and anything unknown read as neutral.
      return 'neutral';
  }
}

export type BreakerTone = 'success' | 'warning' | 'danger';

/** Map the Asset Service breaker state to a tone. */
export function breakerTone(state: string): BreakerTone {
  if (state === 'open') return 'danger';
  if (state === 'half_open') return 'warning';
  return 'success';
}

/** Latest datapoint value, or null when the series has no datapoints (no recent activity). */
export function latestValue(series: MetricSeries): number | null {
  if (!series.datapoints || series.datapoints.length === 0) return null;
  return series.datapoints[series.datapoints.length - 1]?.v ?? null;
}
