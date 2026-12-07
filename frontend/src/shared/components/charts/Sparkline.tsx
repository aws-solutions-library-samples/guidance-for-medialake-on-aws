/**
 * Sparkline — tiny dependency-light area + line chart for inline trends.
 *
 * Uses only @visx/scale + @visx/shape so it stays cheap when rendered across
 * many rows/cards. Scales to its container (viewBox), no axes/tooltip, and no
 * second animation runtime.
 */

import { useId, useMemo } from 'react';
import { scaleLinear } from '@visx/scale';
import { AreaClosed, LinePath } from '@visx/shape';
import { CHART_SERIES_COLORS } from './chartTheme';
import type { ChartDatapoint } from './types';

export interface SparklineProps {
  data: ChartDatapoint[];
  /** Logical viewBox width (coordinate precision); the SVG scales to its container. */
  width?: number;
  height?: number;
  /** Stroke/fill color — defaults to the primary series token. */
  color?: string;
  /** Accessible label (already translated by the caller). */
  ariaLabel: string;
}

export function Sparkline({
  data,
  width = 120,
  height = 36,
  color = CHART_SERIES_COLORS[0],
  ariaLabel,
}: SparklineProps) {
  const gradientId = useId();
  const padding = 2;

  const { xScale, yScale } = useMemo(() => {
    const maxY = Math.max(1, ...data.map((d) => d.v));
    return {
      xScale: scaleLinear({
        domain: [0, Math.max(1, data.length - 1)],
        range: [padding, width - padding],
      }),
      yScale: scaleLinear({ domain: [0, maxY], range: [height - padding, padding] }),
    };
  }, [data, width, height]);

  if (data.length === 0) {
    return (
      <svg
        width="100%"
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        preserveAspectRatio="none"
        role="img"
        aria-label={ariaLabel}
        className="block"
      />
    );
  }

  const getX = (_d: ChartDatapoint, i: number) => xScale(i);
  const getY = (d: ChartDatapoint) => yScale(d.v);

  return (
    <svg
      width="100%"
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      preserveAspectRatio="none"
      role="img"
      aria-label={ariaLabel}
      className="block"
    >
      <defs>
        <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={color} stopOpacity={0.25} />
          <stop offset="100%" stopColor={color} stopOpacity={0.02} />
        </linearGradient>
      </defs>
      <AreaClosed<ChartDatapoint>
        data={data}
        x={getX}
        y={getY}
        yScale={yScale}
        fill={`url(#${gradientId})`}
        stroke="transparent"
      />
      <LinePath<ChartDatapoint>
        data={data}
        x={getX}
        y={getY}
        stroke={color}
        strokeWidth={1.5}
        vectorEffect="non-scaling-stroke"
      />
    </svg>
  );
}
