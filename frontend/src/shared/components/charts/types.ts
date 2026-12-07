/**
 * Shared chart types.
 *
 * Domain-agnostic shapes so chart components can be reused across MediaLake
 * (connectors, assets, pipelines, dashboards, ...). Feature data should be
 * mapped into these shapes at the call site.
 */

export interface ChartDatapoint {
  /**
   * Point position on the x-axis. For time-series charts this is an ISO-8601
   * string or epoch milliseconds; index-based charts (sparklines) ignore it.
   */
  t: string | number;
  /** Point value on the y-axis. */
  v: number;
}

export interface ChartSeries {
  /** Stable identifier, used as the React key and to look a series up. */
  id: string;
  /** Human-readable label shown in legends/tooltips. */
  label: string;
  /** Ordered datapoints. */
  datapoints: ChartDatapoint[];
  /** Optional explicit color (CSS color or token var); falls back to the palette. */
  color?: string;
}

/**
 * One contiguous run of time in a single state.
 *
 * `band` is an opaque string here on purpose: the chart module is domain-agnostic
 * and must not import a health vocabulary. Callers supply the state keys they use
 * and a resolver that turns them into colours.
 */
export interface BandSegment {
  /** State key for this run (e.g. a health band). Resolved to a colour by the caller. */
  band: string;
  /** ISO-8601 timestamp of the run's FIRST bucket. */
  start: string;
  /**
   * ISO-8601 timestamp of the run's LAST bucket — inclusive, not an exclusive end.
   *
   * The renderer extends the drawn width by one bucket period so the final bucket
   * is visible. Treating this as exclusive would silently drop the last bucket of
   * every run, which is exactly the bucket an operator is looking at during an
   * incident.
   */
  end: string;
}

/** One row of a band timeline: a subject and its state over time. */
export interface BandSeries {
  /** Stable identifier, used as the React key and reported on interaction. */
  id: string;
  /** Human-readable row label. */
  label: string;
  /** Contiguous runs, ordered by time. */
  segments: BandSegment[];
  /**
   * Optional emphasis for a rollup row, so the platform row can be visually
   * distinguished from the subjects that feed it.
   */
  emphasis?: boolean;
}

/** A point-in-time annotation drawn above the strips (deploy, alarm, ...). */
export interface TimelineMarker {
  /** Marker category, used to pick a glyph. */
  kind: string;
  /** ISO-8601 timestamp. */
  at: string;
  /** Short label shown in the marker's tooltip. */
  label: string;
  /** Optional supporting detail for the tooltip. */
  detail?: string;
  /**
   * The `id` of the row this marker belongs to, when known. An attributed marker is
   * drawn on its row as well as in the marker lane, highlights that row on hover or
   * focus, and is activatable when `onSelectMarker` is supplied. An id that matches
   * no row is treated as unattributed rather than guessed at.
   */
  subject?: string;
}
