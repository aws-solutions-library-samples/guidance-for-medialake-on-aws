/**
 * TimeSeriesChart — multi-series line chart (visx) with axis, grid, and a
 * crosshair tooltip. Styled with centralized chart tokens so it tracks the
 * active theme. Responsive width via ParentSize, fixed height.
 */

import { useCallback, useMemo } from 'react';
import { Group } from '@visx/group';
import { scaleLinear, scaleTime } from '@visx/scale';
import { LinePath } from '@visx/shape';
import { AxisBottom, AxisLeft } from '@visx/axis';
import { GridRows } from '@visx/grid';
import { ParentSize } from '@visx/responsive';
import { useTooltip, useTooltipInPortal } from '@visx/tooltip';
import { CHART_TOKENS, DEFAULT_CHART_MARGIN, seriesColor } from './chartTheme';
import type { ChartSeries, TimelineMarker } from './types';
import { useTimeBrush } from './useTimeBrush';

interface Point {
  x: number;
  y: number;
}

interface TooltipDatum {
  tMs: number;
  values: { label: string; value: number; color: string }[];
}

export interface TimeSeriesChartProps {
  series: ChartSeries[];
  height?: number;
  /** Optional palette override (per series, by index). */
  colors?: string[];
  ariaLabel: string;
  emptyLabel: string;
  formatValue?: (v: number) => string;
  formatTime?: (ms: number) => string;
  /**
   * Point-in-time annotations drawn as vertical rules over the plot (deploys,
   * alarms). Timestamps outside the data's time domain are clipped by the scale, so
   * a marker for a window the series does not cover simply does not render.
   */
  markers?: TimelineMarker[];
  /** Drag across the plot to select a range (brush-to-zoom). */
  onBrush?: (start: Date, end: Date) => void;
}

interface ChartInnerProps extends TimeSeriesChartProps {
  width: number;
  height: number;
  formatValue: (v: number) => string;
  formatTime: (ms: number) => string;
}

function colorAt(series: ChartSeries[], index: number, palette?: string[]): string {
  return series[index].color ?? palette?.[index % palette.length] ?? seriesColor(index);
}

function ChartInner({
  width,
  height,
  series,
  colors,
  ariaLabel,
  emptyLabel,
  formatValue,
  formatTime,
  markers,
  onBrush,
}: ChartInnerProps) {
  const margin = DEFAULT_CHART_MARGIN;
  const innerW = Math.max(0, width - margin.left - margin.right);
  const innerH = Math.max(0, height - margin.top - margin.bottom);

  const parsed = useMemo<Point[][]>(
    () => series.map((s) => s.datapoints.map((d) => ({ x: new Date(d.t).getTime(), y: d.v }))),
    [series]
  );

  const allPoints = useMemo(() => parsed.flat(), [parsed]);
  const hasData = allPoints.length > 0;

  const xScale = useMemo(() => {
    const xs = allPoints.map((p) => p.x);
    const domain: [Date, Date] = hasData
      ? [new Date(Math.min(...xs)), new Date(Math.max(...xs))]
      : [new Date(0), new Date(1)];
    return scaleTime({ domain, range: [0, innerW] });
  }, [allPoints, hasData, innerW]);

  const yScale = useMemo(() => {
    const maxY = Math.max(1, ...allPoints.map((p) => p.y));
    return scaleLinear({ domain: [0, maxY], range: [innerH, 0], nice: true });
  }, [allPoints, innerH]);

  // Reference timestamps from the longest series, used for tooltip snapping.
  const refTimes = useMemo(() => {
    let longest: number[] = [];
    for (const pts of parsed) {
      if (pts.length > longest.length) longest = pts.map((p) => p.x);
    }
    return longest;
  }, [parsed]);

  const { showTooltip, hideTooltip, tooltipData, tooltipLeft, tooltipTop, tooltipOpen } =
    useTooltip<TooltipDatum>();
  const { containerRef, TooltipInPortal } = useTooltipInPortal({
    scroll: true,
    detectBounds: true,
  });

  const brush = useTimeBrush({
    plotLeft: margin.left,
    plotWidth: innerW,
    invert: (x) => xScale.invert(x),
    onBrush,
  });

  const handleMove = useCallback(
    (event: React.MouseEvent<SVGRectElement>) => {
      if (!hasData || refTimes.length === 0) return;
      const bounds = event.currentTarget.getBoundingClientRect();
      const mouseX = event.clientX - bounds.left;
      const xMs = xScale.invert(mouseX).getTime();

      let nearest = refTimes[0];
      for (const t of refTimes) {
        if (Math.abs(t - xMs) < Math.abs(nearest - xMs)) nearest = t;
      }

      const values = series.map((s, i) => {
        const dp = s.datapoints.find((d) => new Date(d.t).getTime() === nearest);
        return {
          label: s.label,
          value: dp ? dp.v : 0,
          color: colorAt(series, i, colors),
        };
      });

      showTooltip({
        tooltipData: { tMs: nearest, values },
        tooltipLeft: margin.left + xScale(new Date(nearest)),
        tooltipTop: margin.top,
      });
    },
    [hasData, refTimes, xScale, series, colors, showTooltip, margin.left, margin.top]
  );

  if (width === 0) return null;

  if (!hasData) {
    return (
      <div
        className="flex items-center justify-center text-sm text-text-secondary"
        style={{ height }}
      >
        {emptyLabel}
      </div>
    );
  }

  return (
    <div
      ref={containerRef}
      className={`relative ${onBrush ? 'cursor-crosshair' : ''}`}
      style={brush.style}
      {...brush.handlers}
    >
      <svg width={width} height={height} role="img" aria-label={ariaLabel}>
        <Group left={margin.left} top={margin.top}>
          <GridRows
            scale={yScale}
            width={innerW}
            numTicks={4}
            stroke={CHART_TOKENS.grid}
            strokeOpacity={0.3}
          />
          {parsed.map((pts, i) => (
            <LinePath<Point>
              key={series[i].id}
              data={pts}
              x={(p) => xScale(new Date(p.x))}
              y={(p) => yScale(p.y)}
              stroke={colorAt(series, i, colors)}
              strokeWidth={1.75}
            />
          ))}
          {/* Point-in-time markers (deploys, alarms) as vertical rules. Drawn after
              the lines so they sit on top, and only within the plotted time domain —
              a marker outside the window would land at a clamped edge and lie about
              when it happened, so those are skipped. */}
          {(markers ?? []).map((marker, index) => {
            const atMs = new Date(marker.at).getTime();
            const [d0, d1] = xScale.domain() as [Date, Date];
            if (atMs < d0.getTime() || atMs > d1.getTime()) return null;
            const x = xScale(new Date(atMs));
            const isAlarm = marker.kind === 'alarm';
            const stroke = isAlarm ? CHART_TOKENS.alarmMarker : CHART_TOKENS.deployMarker;
            return (
              <g key={`${marker.kind}-${marker.at}-${index}`}>
                <line
                  x1={x}
                  x2={x}
                  y1={0}
                  y2={innerH}
                  stroke={stroke}
                  strokeWidth={1}
                  strokeDasharray={isAlarm ? undefined : '2,2'}
                  strokeOpacity={0.7}
                />
                <title>{marker.detail ? `${marker.label} — ${marker.detail}` : marker.label}</title>
                <polygon points={`${x - 3},0 ${x + 3},0 ${x},5`} fill={stroke} fillOpacity={0.9} />
              </g>
            );
          })}
          <AxisLeft
            scale={yScale}
            numTicks={4}
            stroke={CHART_TOKENS.axis}
            tickStroke={CHART_TOKENS.axis}
            tickFormat={(v) => formatValue(Number(v))}
            tickLabelProps={() => ({
              fill: CHART_TOKENS.axisLabel,
              fontSize: 10,
              textAnchor: 'end',
              dx: -4,
              dy: 3,
            })}
          />
          <AxisBottom
            scale={xScale}
            top={innerH}
            numTicks={4}
            stroke={CHART_TOKENS.axis}
            tickStroke={CHART_TOKENS.axis}
            tickFormat={(v) => formatTime(Number(v))}
            tickLabelProps={() => ({
              fill: CHART_TOKENS.axisLabel,
              fontSize: 10,
              textAnchor: 'middle',
              dy: 4,
            })}
          />
          {tooltipOpen && tooltipData && (
            <line
              x1={xScale(new Date(tooltipData.tMs))}
              x2={xScale(new Date(tooltipData.tMs))}
              y1={0}
              y2={innerH}
              stroke={CHART_TOKENS.crosshair}
              strokeDasharray="3,3"
              strokeOpacity={0.5}
            />
          )}
          {brush.selection && (
            <rect
              data-testid="brush-selection"
              x={brush.selection.x0}
              y={0}
              width={brush.selection.x1 - brush.selection.x0}
              height={innerH}
              fill={CHART_TOKENS.brush}
              fillOpacity={0.15}
              stroke={CHART_TOKENS.brush}
              strokeOpacity={0.8}
              pointerEvents="none"
            />
          )}
          <rect
            width={innerW}
            height={innerH}
            fill="transparent"
            onMouseMove={handleMove}
            onMouseLeave={hideTooltip}
          />
        </Group>
      </svg>

      {tooltipOpen && tooltipData && (
        <TooltipInPortal
          key={tooltipData.tMs}
          left={tooltipLeft}
          top={tooltipTop}
          // visx 4 drops `position: absolute` along with its default styles when
          // `unstyled` is set, unless asked to keep it. Without this the tooltip
          // rendered in normal flow at the bottom of <body>, thousands of pixels
          // below the chart, so hovering appeared to show nothing.
          applyPositionStyle
          unstyled
          className="z-50 max-w-xs rounded-md border border-border bg-surface-elevated-bg px-2.5 py-2 text-xs shadow-lg surface-elevated-backdrop"
        >
          <div className="font-medium text-text">{formatTime(tooltipData.tMs)}</div>
          <div className="mt-1 space-y-0.5">
            {tooltipData.values.map((entry) => (
              <div key={entry.label} className="flex items-center justify-between gap-3">
                <span className="flex items-center gap-1.5 text-text-secondary">
                  <span
                    className="inline-block w-2 h-2 rounded-full"
                    style={{ backgroundColor: entry.color }}
                  />
                  {entry.label}
                </span>
                <span className="font-medium text-text">{formatValue(entry.value)}</span>
              </div>
            ))}
          </div>
        </TooltipInPortal>
      )}
    </div>
  );
}

export function TimeSeriesChart({
  series,
  height = 220,
  colors,
  ariaLabel,
  emptyLabel,
  formatValue = (v) => v.toLocaleString(),
  formatTime = (ms) =>
    new Date(ms).toLocaleString(undefined, {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    }),
  markers,
  onBrush,
}: TimeSeriesChartProps) {
  // Wrap ParentSize in an explicitly-sized box. ParentSize's div is width:100% /
  // height:100%; inside an auto-height card those percentages resolve to 0 and the
  // chart collapses (renders nothing). Giving the wrapper a real height + full width
  // lets ParentSize measure a valid box.
  return (
    <div className="w-full" style={{ height }}>
      <ParentSize debounceTime={0}>
        {({ width }) =>
          width > 0 ? (
            <ChartInner
              width={width}
              height={height}
              series={series}
              colors={colors}
              ariaLabel={ariaLabel}
              emptyLabel={emptyLabel}
              formatValue={formatValue}
              formatTime={formatTime}
              markers={markers}
              onBrush={onBrush}
            />
          ) : null
        }
      </ParentSize>
    </div>
  );
}
