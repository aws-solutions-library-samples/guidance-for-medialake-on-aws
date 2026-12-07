/**
 * TimeSeriesChart marker overlay.
 *
 * The chart's own line/axis rendering is exercised elsewhere; this file pins the one
 * behaviour added for the per-service page — deploy/alarm markers drawn as vertical
 * rules, and the clipping rule that a marker outside the data's time domain does not
 * render (which would otherwise land clamped at an edge and lie about when it
 * happened).
 *
 * ParentSize measures via ResizeObserver, absent in jsdom, so it is stubbed with a
 * fixed width — the same concession the StatusTimeline tests make.
 */

import { render } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { TimeSeriesChart } from '../TimeSeriesChart';
import type { ChartSeries, TimelineMarker } from '../types';

vi.mock('@visx/responsive', () => ({
  ParentSize: ({ children }: { children: (size: { width: number; height: number }) => unknown }) =>
    children({ width: 800, height: 200 }),
}));

const SERIES: ChartSeries[] = [
  {
    id: 'invocations',
    label: 'Invocations',
    datapoints: [
      { t: '2026-07-28T12:00:00Z', v: 10 },
      { t: '2026-07-28T12:30:00Z', v: 20 },
      { t: '2026-07-28T13:00:00Z', v: 15 },
    ],
  },
];

function renderChart(markers?: TimelineMarker[]) {
  return render(
    <TimeSeriesChart series={SERIES} ariaLabel="test" emptyLabel="empty" markers={markers} />
  );
}

describe('TimeSeriesChart markers', () => {
  it('renders a rule for a marker inside the time domain', () => {
    const { container } = renderChart([
      {
        kind: 'deploy',
        at: '2026-07-28T12:30:00Z',
        label: 'Deployed v42',
        detail: 'assets stack',
      },
    ]);
    // The marker carries a <title> for its tooltip; that is the unambiguous signal
    // it rendered, independent of the many structural lines (grid, crosshair).
    const titles = [...container.querySelectorAll('title')].map((n) => n.textContent);
    expect(titles).toContain('Deployed v42 — assets stack');
  });

  it('does not render a marker outside the data time domain', () => {
    const { container } = renderChart([
      { kind: 'alarm', at: '2020-01-01T00:00:00Z', label: 'Ancient alarm' },
    ]);
    const titles = [...container.querySelectorAll('title')].map((n) => n.textContent);
    expect(titles).not.toContain('Ancient alarm');
  });

  it('renders nothing marker-related when no markers are given', () => {
    const { container } = renderChart();
    expect(container.querySelector('title')).toBeNull();
  });
});
