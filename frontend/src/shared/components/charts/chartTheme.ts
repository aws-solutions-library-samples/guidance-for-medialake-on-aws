/**
 * Centralized chart theming for visx components.
 *
 * All chart colors reference semantic design tokens (CSS variables) so charts
 * track the active theme/mode automatically. Keep visual constants here so every
 * shared chart stays consistent — do not hardcode palette colors in components.
 */

/** Ordered series palette (token vars) applied when a series has no explicit color. */
export const CHART_SERIES_COLORS = [
  'var(--color-primary)',
  'var(--color-danger)',
  'var(--color-accent)',
  'var(--color-secondary)',
] as const;

/** Structural colors (axes, gridlines, crosshair) used across charts. */
export const CHART_TOKENS = {
  axis: 'var(--color-border)',
  axisLabel: 'var(--color-text-secondary)',
  grid: 'var(--color-border)',
  crosshair: 'var(--color-text-secondary)',
  /** Emphasised in-chart text, e.g. a rollup row's label. */
  emphasisLabel: 'var(--color-text)',
  /** Neutral point-in-time markers (deploys). */
  deployMarker: 'var(--color-text-secondary)',
  /** Attention-demanding markers (alarm state transitions). */
  alarmMarker: 'var(--color-danger)',
  /**
   * Outline around a marker glyph drawn on top of a band strip, so a red alarm
   * triangle stays distinguishable from a red `error` segment beneath it.
   */
  markerHalo: 'var(--color-surface)',
  /** The drag-to-zoom selection: a translucent fill with a solid edge. */
  brush: 'var(--color-primary)',
} as const;

/** Default plot margins for axis charts. */
export const DEFAULT_CHART_MARGIN = { top: 12, right: 16, bottom: 28, left: 44 } as const;

/** Resolve a series color by index, honoring an explicit override. */
export function seriesColor(index: number, override?: string): string {
  return override ?? CHART_SERIES_COLORS[index % CHART_SERIES_COLORS.length];
}
