/**
 * StatusTimeline — one coloured strip per subject on a shared time axis, with
 * point-in-time markers above them.
 *
 * This is the primary artifact of the platform observability view, and the reason
 * it is a band timeline rather than a grid of status cards is that it answers three
 * questions at once where a grid answers one:
 *
 * 1. **What is wrong** — the colour at the right edge.
 * 2. **When did it start** — the left edge of the bad run.
 * 3. **What changed at the same time** — vertical alignment across rows, plus the
 *    marker layer.
 *
 * The third is the whole point, and it is the thing the CloudWatch console cannot
 * show: CloudWatch plots one metric over time, not 25 services' *derived* state on
 * one axis with deploy markers on it. If `entities` turns red at 14:02, a deploy
 * marker sits at 14:01 and `assets` degrades at 14:03, the diagnosis is finished
 * without opening anything else.
 *
 * Deliberately domain-agnostic, per this module's contract: `band` is an opaque
 * string and the caller supplies `colorForBand` — and, for any band whose meaning is
 * "absence of measurement" rather than a measurement, `hatchedBands`, which renders
 * the run as diagonal stripes instead of a solid fill. Hue alone cannot carry that
 * distinction: grey-vs-green is exactly the difference an operator most needs and can
 * least guess, and it disappears entirely for a colour-blind reader.
 *
 * **Markers linked to rows.** A marker whose `subject` names a row is drawn on that
 * row as well as in the lane, its guide line runs down to the row, and hovering or
 * focusing it outlines the row and bolds its label. With `onSelectMarker` it is a
 * button that drills into the row. A triangle floating above a chart with no row
 * owning it was the original complaint; the link is visible at rest, not only on
 * hover, and its accessible name includes the row's label.
 *
 * **Keyboard and screen-reader access.** Segments that drill down are real tab stops:
 * focusable, named, activated with Enter or Space, with the tooltip following focus
 * as well as hover. Rendering interactivity as mouse-only SVG was the previous state,
 * and it made the primary interaction of the primary view unreachable without a
 * pointer. Callers should still pair the chart with a text alternative for the data
 * itself (a visually-hidden current-state table), since no per-segment labelling
 * makes 25 rows of strips *scannable* by ear.
 */

import { useCallback, useId, useMemo, useState } from 'react';
import { Group } from '@visx/group';
import { scaleBand, scaleTime } from '@visx/scale';
import { Bar } from '@visx/shape';
import { AxisBottom } from '@visx/axis';
import { ParentSize } from '@visx/responsive';
import { useTooltip, useTooltipInPortal } from '@visx/tooltip';
import { CHART_TOKENS } from './chartTheme';
import { labelGutterFor } from './labelGutter';
import type { BandSegment, BandSeries, TimelineMarker } from './types';
import { useTimeBrush } from './useTimeBrush';

/** Row height, and the gap between rows, in pixels. */
const ROW_HEIGHT = 18;
const ROW_PADDING = 0.25;

/** Vertical space reserved above the strips for the marker layer. */
const MARKER_LANE_HEIGHT = 18;

const MARGIN = { top: 8, right: 12, bottom: 24 } as const;

/**
 * Total chart height for a row count. Computable without a width, which matters:
 * visx's `ParentSize` renders its children inside an absolutely-positioned
 * `inset-0; overflow: hidden` div, so the chart contributes no height to the page.
 * With an auto-height wrapper that resolved to zero and the entire timeline was
 * clipped invisible — the SVG was in the DOM, correctly sized and labelled, inside
 * a 0px window. The wrapper must therefore be given this height explicitly.
 */
function chartHeight(rowCount: number): number {
  return MARGIN.top + MARKER_LANE_HEIGHT + rowCount * (ROW_HEIGHT + 4) + MARGIN.bottom;
}

/** Minimum drawn width so a single-bucket run is still clickable, not a hairline. */
const MIN_SEGMENT_WIDTH = 2;

/** Glyph colour per marker kind; one place so the lane and row glyphs agree. */
function markerColor(marker: TimelineMarker): string {
  return marker.kind === 'deploy' ? CHART_TOKENS.deployMarker : CHART_TOKENS.alarmMarker;
}

interface SegmentTooltip {
  kind: 'segment';
  rowId: string;
  rowLabel: string;
  band: string;
  start: string;
  end: string;
}

interface MarkerTooltip {
  kind: 'marker';
  marker: TimelineMarker;
  /** Label of the row the marker belongs to, when attributed. */
  rowLabel?: string;
}

type TooltipDatum = SegmentTooltip | MarkerTooltip;

export interface StatusTimelineProps {
  /** One row per subject. Render order is preserved, so put a rollup row first. */
  series: BandSeries[];
  /**
   * Bucket width in seconds. Required because segment ends are inclusive: without
   * it the last bucket of every run would be invisible.
   */
  periodSeconds: number;
  /** Window bounds as ISO-8601. Supplied rather than derived so an all-empty
   * timeline still renders a correctly-scaled axis instead of collapsing. */
  start: string;
  end: string;
  /** Resolves a band key to a CSS colour. */
  colorForBand: (band: string) => string;
  /**
   * Bands drawn as diagonal hatching rather than solid fill. Supply the bands that
   * mean "no measurement" so their runs are distinguishable from measured state by
   * texture, not only by hue.
   */
  hatchedBands?: readonly string[];
  /** Optional point-in-time annotations drawn above the strips. */
  markers?: TimelineMarker[];
  /** Fired when a segment is activated — by click, Enter, or Space. */
  onSelectSegment?: (rowId: string, segment: BandSegment) => void;
  /**
   * Fired when a marker attributed to a row (`marker.subject`) is activated — by
   * click, Enter, or Space. Unattributed markers stay informational.
   */
  onSelectMarker?: (rowId: string, marker: TimelineMarker) => void;
  /**
   * Drag across the strips to select a range (brush-to-zoom). A press that does not
   * move past the drag threshold is still a click on the segment beneath it.
   */
  onBrush?: (start: Date, end: Date) => void;
  /** Pre-translated. Charts never call useI18n. */
  ariaLabel: string;
  emptyLabel: string;
  /** Pre-translated band name, for the tooltip and the accessible segment name. */
  formatBand?: (band: string) => string;
  /** Locale-aware timestamp for tooltips. Callers should pass one built from the
   * active UI language; the fallback uses the browser locale. */
  formatTime?: (iso: string) => string;
  /** Locale-aware axis tick label. Same contract as `formatTime`. */
  formatTick?: (date: Date) => string;
}

interface InnerProps extends StatusTimelineProps {
  width: number;
  formatBand: (band: string) => string;
  formatTime: (iso: string) => string;
  formatTick: (date: Date) => string;
}

function TimelineInner({
  width,
  series,
  periodSeconds,
  start,
  end,
  colorForBand,
  hatchedBands = [],
  markers = [],
  onSelectSegment,
  onSelectMarker,
  onBrush,
  ariaLabel,
  formatBand,
  formatTime,
  formatTick,
}: InnerProps) {
  const gutter = labelGutterFor(series.map((row) => row.label));
  const innerWidth = Math.max(0, width - gutter - MARGIN.right);
  const stripsHeight = series.length * (ROW_HEIGHT + 4);
  const height = chartHeight(series.length);

  // Pattern ids are namespaced per instance: two timelines on one page would
  // otherwise collide on the id and both resolve to whichever rendered first.
  const patternPrefix = useId();

  const xScale = useMemo(() => {
    const from = new Date(start).getTime();
    const to = new Date(end).getTime();
    // Guard a zero-width domain: visx would map every timestamp to the same pixel
    // and the whole timeline would render as one invisible line.
    const domain: [Date, Date] =
      to > from ? [new Date(from), new Date(to)] : [new Date(from), new Date(from + 1)];
    return scaleTime({ domain, range: [0, innerWidth] });
  }, [start, end, innerWidth]);

  const yScale = useMemo(
    () =>
      scaleBand({
        domain: series.map((row) => row.id),
        range: [0, stripsHeight],
        padding: ROW_PADDING,
      }),
    [series, stripsHeight]
  );

  const { showTooltip, hideTooltip, tooltipData, tooltipLeft, tooltipTop, tooltipOpen } =
    useTooltip<TooltipDatum>();

  /** Row linked to the hovered or focused marker, so it can be highlighted. */
  const [linkedRowId, setLinkedRowId] = useState<string | null>(null);
  /**
   * The marker holding keyboard focus. Drawn as a ring because an SVG `<g>` gets no
   * reliable browser focus outline, so tabbing to a marker looked like nothing
   * happened unless the tooltip happened to be in view.
   */
  const [focusedMarker, setFocusedMarker] = useState<number | null>(null);

  /** Row labels by id, for resolving a marker's subject. */
  const rowLabels = useMemo(() => new Map(series.map((row) => [row.id, row.label])), [series]);

  /** Markers whose subject is a row here, with their x, for the on-row glyph layer. */
  const attributed = useMemo(
    () =>
      markers.flatMap((marker, index) => {
        const x = xScale(new Date(marker.at));
        if (!marker.subject || !rowLabels.has(marker.subject) || !Number.isFinite(x)) return [];
        return [{ marker, index, x, rowId: marker.subject }];
      }),
    [markers, rowLabels, xScale]
  );
  const { containerRef, TooltipInPortal } = useTooltipInPortal({
    scroll: true,
    detectBounds: true,
  });

  const brush = useTimeBrush({
    plotLeft: gutter,
    plotWidth: innerWidth,
    invert: (x) => xScale.invert(x),
    onBrush,
  });

  /** Tooltip + row highlight for a marker, from either of its two glyphs. */
  const showMarker = useCallback(
    (marker: TimelineMarker, rowId: string | undefined, x: number, top: number) => {
      setLinkedRowId(rowId ?? null);
      showTooltip({
        tooltipData: {
          kind: 'marker',
          marker,
          rowLabel: rowId !== undefined ? rowLabels.get(rowId) : undefined,
        },
        tooltipLeft: gutter + x,
        tooltipTop: top,
      });
    },
    [gutter, rowLabels, showTooltip]
  );
  const hideMarker = useCallback(() => {
    setLinkedRowId(null);
    hideTooltip();
  }, [hideTooltip]);

  /** Pixel span of one segment, extending by a period because `end` is inclusive. */
  const spanFor = useCallback(
    (segment: BandSegment) => {
      const from = new Date(segment.start).getTime();
      const to = new Date(segment.end).getTime() + periodSeconds * 1000;
      const x = xScale(new Date(from));
      const w = Math.max(MIN_SEGMENT_WIDTH, xScale(new Date(to)) - x);
      return { x, w };
    },
    [xScale, periodSeconds]
  );

  const handleSegmentEnter = useCallback(
    (row: BandSeries, segment: BandSegment, x: number, y: number) => {
      showTooltip({
        tooltipData: {
          kind: 'segment',
          rowId: row.id,
          rowLabel: row.label,
          band: segment.band,
          start: segment.start,
          end: segment.end,
        },
        tooltipLeft: gutter + x,
        tooltipTop: y,
      });
    },
    [gutter, showTooltip]
  );

  /** The bands that actually appear hatched in this data, for the `<defs>`. */
  const hatchedInUse = useMemo(() => {
    const inUse = new Set<string>();
    for (const row of series) {
      for (const segment of row.segments) {
        if (hatchedBands.includes(segment.band)) inUse.add(segment.band);
      }
    }
    return [...inUse];
  }, [series, hatchedBands]);

  const fillFor = (band: string) =>
    hatchedBands.includes(band) ? `url(#${patternPrefix}-hatch-${band})` : colorForBand(band);

  const segmentLabel = (row: BandSeries, segment: BandSegment) =>
    `${row.label}: ${formatBand(segment.band)}, ${formatTime(segment.start)}` +
    (segment.start !== segment.end ? ` – ${formatTime(segment.end)}` : '');

  return (
    <div
      ref={containerRef}
      className={`relative ${onBrush ? 'cursor-crosshair' : ''}`}
      style={brush.style}
      {...brush.handlers}
    >
      <svg width={width} height={height} role="img" aria-label={ariaLabel}>
        <defs>
          {/* Diagonal hatch per band that needs one, striped in the band's own
              colour over a faint wash of it, so the run stays attributable to its
              band while reading as "textured" rather than "filled". */}
          {hatchedInUse.map((band) => (
            <pattern
              key={band}
              id={`${patternPrefix}-hatch-${band}`}
              width={6}
              height={6}
              patternUnits="userSpaceOnUse"
              patternTransform="rotate(45)"
            >
              <rect width={6} height={6} fill={colorForBand(band)} fillOpacity={0.18} />
              <line x1={0} y1={0} x2={0} y2={6} stroke={colorForBand(band)} strokeWidth={2} />
            </pattern>
          ))}
        </defs>
        <Group left={gutter} top={MARGIN.top}>
          {/* Marker lane. Drawn first so a strip can never cover a marker. */}
          {markers.map((marker, index) => {
            const x = xScale(new Date(marker.at));
            if (!Number.isFinite(x)) return null;
            // Attributed only when the subject is a row on this chart; anything
            // else draws exactly as an unattributed marker did.
            const rowLabel = marker.subject ? rowLabels.get(marker.subject) : undefined;
            const rowId = rowLabel !== undefined ? marker.subject : undefined;
            const rowY = rowId !== undefined ? (yScale(rowId) ?? 0) : 0;
            const activatable = rowId !== undefined && Boolean(onSelectMarker);
            const show = () => showMarker(marker, rowId, x, 0);
            const hide = hideMarker;
            const activate = () => {
              if (rowId !== undefined) onSelectMarker?.(rowId, marker);
            };
            // The guide line runs to the linked row's centre, so the eye follows it
            // to the service; an unattributed marker spans every row as before.
            const guideEnd =
              rowId !== undefined
                ? MARKER_LANE_HEIGHT / 2 + rowY + yScale.bandwidth() / 2
                : MARKER_LANE_HEIGHT / 2 + stripsHeight;
            return (
              // A tab stop like the segments below it: the marker layer is the
              // "what changed at the same time" half of the diagnosis, and its
              // detail was pointer-only while the strips were keyboard-reachable.
              <g
                key={`${marker.kind}-${marker.at}-${index}`}
                transform={`translate(${x}, ${MARKER_LANE_HEIGHT / 2})`}
                tabIndex={0}
                role={activatable ? 'button' : 'img'}
                aria-label={
                  rowLabel !== undefined
                    ? `${marker.label}, ${rowLabel}, ${formatTime(marker.at)}`
                    : `${marker.label}, ${formatTime(marker.at)}`
                }
                data-subject={rowId}
                className={activatable ? 'cursor-pointer' : undefined}
                onMouseEnter={show}
                onMouseLeave={hide}
                onFocus={() => {
                  setFocusedMarker(index);
                  show();
                }}
                onBlur={() => {
                  setFocusedMarker(null);
                  hide();
                }}
                onClick={activatable ? activate : undefined}
                // Not the start of a zoom: a press on a marker is a click on it.
                onPointerDown={(event) => event.stopPropagation()}
                onKeyDown={(event) => {
                  if (activatable && (event.key === 'Enter' || event.key === ' ')) {
                    event.preventDefault();
                    activate();
                  } else if (event.key === 'Escape') {
                    hide();
                  }
                }}
              >
                {/* Transparent hit area: the glyphs are 6–8px, and deploys cluster, so
                    the bare shape was a near-impossible hover target. */}
                <circle r={7} fill="transparent" />
                {focusedMarker === index && (
                  <circle
                    data-testid="marker-focus-ring"
                    r={7}
                    fill="none"
                    stroke={CHART_TOKENS.emphasisLabel}
                    strokeWidth={1.5}
                    pointerEvents="none"
                  />
                )}
                {/* A diamond for a deploy, a triangle for anything else (alarms). */}
                {marker.kind === 'deploy' ? (
                  <rect
                    x={-3}
                    y={-3}
                    width={6}
                    height={6}
                    transform="rotate(45)"
                    fill={CHART_TOKENS.deployMarker}
                  />
                ) : (
                  <polygon points="0,-4 4,3 -4,3" fill={CHART_TOKENS.alarmMarker} />
                )}
                <line
                  x1={0}
                  y1={4}
                  x2={0}
                  y2={guideEnd}
                  stroke={rowId !== undefined ? markerColor(marker) : CHART_TOKENS.grid}
                  strokeOpacity={rowId !== undefined ? 0.6 : 0.35}
                  strokeDasharray="2,3"
                />
              </g>
            );
          })}

          <Group top={MARKER_LANE_HEIGHT}>
            {series.map((row) => {
              const y = yScale(row.id) ?? 0;
              const rowHeight = yScale.bandwidth();
              return (
                <Group key={row.id}>
                  {/* Row label in the gutter, outside the plot area. */}
                  <text
                    x={-8}
                    y={y + rowHeight / 2}
                    textAnchor="end"
                    dominantBaseline="middle"
                    fontSize={11}
                    fontWeight={row.emphasis || linkedRowId === row.id ? 600 : 400}
                    fill={row.emphasis ? CHART_TOKENS.emphasisLabel : CHART_TOKENS.axisLabel}
                  >
                    {row.label}
                  </text>
                  {/* Track behind the segments, so a gap in coverage is visible as a
                      gap rather than as background. */}
                  <Bar
                    x={0}
                    y={y}
                    width={innerWidth}
                    height={rowHeight}
                    fill={CHART_TOKENS.grid}
                    fillOpacity={0.12}
                    rx={2}
                  />
                  {/* Outline on the row a hovered or focused marker belongs to.
                      Drawn as a stroke, not a fill, so the band colours underneath
                      stay readable; non-colour (shape) cue alongside the bold label. */}
                  {linkedRowId === row.id && (
                    <rect
                      data-testid="linked-row-outline"
                      x={-1}
                      y={y - 1}
                      width={innerWidth + 2}
                      height={rowHeight + 2}
                      fill="none"
                      stroke={CHART_TOKENS.alarmMarker}
                      strokeWidth={1.5}
                      rx={3}
                      pointerEvents="none"
                    />
                  )}
                  {row.segments.map((segment, index) => {
                    const { x, w } = spanFor(segment);
                    if (!Number.isFinite(x) || !Number.isFinite(w)) return null;
                    const interactive = Boolean(onSelectSegment);
                    return (
                      <Bar
                        key={`${segment.start}-${index}`}
                        x={x}
                        y={y}
                        width={w}
                        height={rowHeight}
                        fill={fillFor(segment.band)}
                        rx={2}
                        className={interactive ? 'cursor-pointer' : undefined}
                        // A real tab stop when it drills down, with the tooltip
                        // following focus as well as hover.
                        tabIndex={interactive ? 0 : undefined}
                        role={interactive ? 'button' : undefined}
                        aria-label={interactive ? segmentLabel(row, segment) : undefined}
                        onMouseEnter={() => handleSegmentEnter(row, segment, x, y)}
                        onMouseLeave={hideTooltip}
                        onFocus={() => handleSegmentEnter(row, segment, x, y)}
                        onBlur={hideTooltip}
                        onClick={() => onSelectSegment?.(row.id, segment)}
                        onKeyDown={(event) => {
                          if (event.key === 'Enter' || event.key === ' ') {
                            event.preventDefault();
                            onSelectSegment?.(row.id, segment);
                          } else if (event.key === 'Escape') {
                            hideTooltip();
                          }
                        }}
                      />
                    );
                  })}
                </Group>
              );
            })}
          </Group>

          {/* The marker's glyph again, on the row it belongs to, so the link is
              visible without hovering — the bug this exists for was a triangle
              above the chart that no row owned. Drawn after the strips so a red
              `error` segment cannot hide it, outlined so it stays distinct from
              that segment.

              Hoverable and clickable like the lane glyph. It used to be
              `pointer-events: none`, so hovering the triangle an operator actually
              sees on the bar showed the *segment's* tooltip and clicking it drilled
              in as a segment — the alarm's own detail was only reachable from the
              lane above. Hidden from assistive tech: the lane glyph is the tab stop
              and its accessible name already includes the row. */}
          <Group top={MARKER_LANE_HEIGHT} aria-hidden="true">
            {attributed.map(({ marker, index, x, rowId }) => {
              const y = (yScale(rowId) ?? 0) + yScale.bandwidth() / 2;
              const activatable = Boolean(onSelectMarker);
              return (
                <g
                  key={`row-${marker.kind}-${marker.at}-${index}`}
                  transform={`translate(${x}, ${y})`}
                  className={activatable ? 'cursor-pointer' : undefined}
                  onMouseEnter={() => showMarker(marker, rowId, x, MARKER_LANE_HEIGHT + y)}
                  onMouseLeave={hideMarker}
                  onPointerDown={(event) => event.stopPropagation()}
                  onClick={(event) => {
                    // Not a click on the segment underneath.
                    event.stopPropagation();
                    onSelectMarker?.(rowId, marker);
                  }}
                >
                  <circle r={7} fill="transparent" />
                  {focusedMarker === index && (
                    <circle
                      r={7}
                      fill="none"
                      stroke={CHART_TOKENS.emphasisLabel}
                      strokeWidth={1.5}
                      pointerEvents="none"
                    />
                  )}
                  <polygon
                    data-testid="marker-row-glyph"
                    data-subject={rowId}
                    points="0,-4 4,3 -4,3"
                    fill={markerColor(marker)}
                    stroke={CHART_TOKENS.markerHalo}
                    strokeWidth={1}
                  />
                </g>
              );
            })}
          </Group>

          {brush.selection && (
            <rect
              data-testid="brush-selection"
              x={brush.selection.x0}
              y={0}
              width={brush.selection.x1 - brush.selection.x0}
              height={MARKER_LANE_HEIGHT + stripsHeight}
              fill={CHART_TOKENS.brush}
              fillOpacity={0.15}
              stroke={CHART_TOKENS.brush}
              strokeOpacity={0.8}
              pointerEvents="none"
            />
          )}

          <AxisBottom
            scale={xScale}
            top={MARKER_LANE_HEIGHT + stripsHeight + 4}
            numTicks={Math.max(2, Math.floor(innerWidth / 110))}
            // Localised, unlike the visx/d3 default, which renders English month
            // abbreviations and 12-hour clock regardless of the UI language.
            tickFormat={(value) =>
              formatTick(value instanceof Date ? value : new Date(Number(value)))
            }
            stroke={CHART_TOKENS.axis}
            tickStroke={CHART_TOKENS.axis}
            tickLabelProps={() => ({
              fill: CHART_TOKENS.axisLabel,
              fontSize: 10,
              textAnchor: 'middle',
            })}
          />
        </Group>
      </svg>

      {tooltipOpen && tooltipData && (
        <TooltipInPortal
          top={tooltipTop}
          left={tooltipLeft}
          // visx 4 drops `position: absolute` along with its default styles when
          // `unstyled` is set, unless asked to keep it. Without this the tooltip
          // rendered in normal flow at the bottom of <body>, thousands of pixels
          // below the chart, so hovering appeared to show nothing.
          applyPositionStyle
          unstyled
          className="z-50 max-w-xs pointer-events-none rounded-md border border-border bg-surface-elevated-bg px-2.5 py-2 text-xs shadow-lg surface-elevated-backdrop"
        >
          {tooltipData.kind === 'segment' ? (
            <div className="space-y-1">
              <div className="font-medium text-text">{tooltipData.rowLabel}</div>
              <div className="flex items-center gap-1.5 text-text-secondary">
                <span
                  aria-hidden="true"
                  className="inline-block h-2 w-2 rounded-full"
                  style={{ backgroundColor: colorForBand(tooltipData.band) }}
                />
                {formatBand(tooltipData.band)}
              </div>
              <div className="text-text-secondary">
                {formatTime(tooltipData.start)}
                {tooltipData.start !== tooltipData.end ? ` – ${formatTime(tooltipData.end)}` : ''}
              </div>
            </div>
          ) : (
            <div className="space-y-1">
              <div className="font-medium text-text">{tooltipData.marker.label}</div>
              {tooltipData.rowLabel && <div className="text-text">{tooltipData.rowLabel}</div>}
              {tooltipData.marker.detail && (
                <div className="text-text-secondary">{tooltipData.marker.detail}</div>
              )}
              <div className="text-text-secondary">{formatTime(tooltipData.marker.at)}</div>
            </div>
          )}
        </TooltipInPortal>
      )}
    </div>
  );
}

export function StatusTimeline({
  formatBand = (band) => band,
  formatTime = (iso) =>
    new Date(iso).toLocaleString(undefined, {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    }),
  formatTick = (date) =>
    new Intl.DateTimeFormat(undefined, {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    }).format(date),
  ...props
}: StatusTimelineProps) {
  const { series, emptyLabel } = props;

  if (series.length === 0) {
    return (
      <div className="flex items-center justify-center py-8 text-sm text-text-secondary">
        {emptyLabel}
      </div>
    );
  }

  // Height is content-driven (one row per subject), but it must be set on the
  // wrapper explicitly: ParentSize absolutely positions its children, so the chart
  // cannot size its own container — see `chartHeight`.
  return (
    <div className="w-full" style={{ height: chartHeight(series.length) }}>
      <ParentSize debounceTime={0}>
        {({ width }) =>
          width > 0 ? (
            <TimelineInner
              {...props}
              width={width}
              formatBand={formatBand}
              formatTime={formatTime}
              formatTick={formatTick}
            />
          ) : null
        }
      </ParentSize>
    </div>
  );
}
