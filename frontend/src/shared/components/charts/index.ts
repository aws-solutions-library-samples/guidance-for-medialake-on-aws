/**
 * Shared chart components (visx) — reusable across MediaLake features.
 *
 * Import from `@/shared/components/charts`. visx and chart theming are
 * centralized here; feature code maps its data into `ChartSeries`/`ChartDatapoint`
 * and never imports visx directly.
 */

export { Sparkline } from './Sparkline';
export type { SparklineProps } from './Sparkline';

export { TimeSeriesChart } from './TimeSeriesChart';
export type { TimeSeriesChartProps } from './TimeSeriesChart';

export { StatusTimeline } from './StatusTimeline';
export type { StatusTimelineProps } from './StatusTimeline';

export { useTimeBrush, DRAG_THRESHOLD_PX } from './useTimeBrush';
export type { TimeBrushOptions, TimeBrushSelection } from './useTimeBrush';

export type { BandSegment, BandSeries, ChartDatapoint, ChartSeries, TimelineMarker } from './types';

export { CHART_SERIES_COLORS, CHART_TOKENS, DEFAULT_CHART_MARGIN, seriesColor } from './chartTheme';
