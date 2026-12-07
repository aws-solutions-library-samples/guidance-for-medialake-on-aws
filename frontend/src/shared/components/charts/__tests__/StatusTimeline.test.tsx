/**
 * StatusTimeline — the band-strip chart behind the platform observability view.
 *
 * ParentSize measures a real box, which jsdom reports as 0×0, so these tests stub
 * the measured width. That is the only concession to the environment; everything
 * else asserts on the rendered SVG geometry, because the geometry is where the
 * correctness lives — an off-by-one-bucket segment width is invisible in a
 * snapshot and obvious in an incident.
 */

import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { StatusTimeline } from '../StatusTimeline';
import type { BandSeries, TimelineMarker } from '../types';

const START = '2026-07-28T12:00:00Z';
const END = '2026-07-28T13:00:00Z';
const PERIOD = 300; // 5-minute buckets, so 12 buckets across the window

const COLORS: Record<string, string> = {
  healthy: 'rgb(0, 255, 0)',
  degraded: 'rgb(255, 255, 0)',
  error: 'rgb(255, 0, 0)',
  unknown: 'rgb(128, 128, 128)',
};

const colorForBand = (band: string) => COLORS[band] ?? 'rgb(0, 0, 0)';

/**
 * ParentSize measures via ResizeObserver, which jsdom does not implement, so it
 * would render a 0-width box forever and the chart would correctly bail out. Stub
 * it with a fixed width so the geometry assertions below have real numbers to
 * check. 1000px viewport - 96px label gutter - 12px right margin = 892px of plot.
 */
const VIEWPORT_WIDTH = 1000;
const INNER_WIDTH = 892;

vi.mock('@visx/responsive', () => ({
  ParentSize: ({ children }: { children: (size: { width: number; height: number }) => unknown }) =>
    children({ width: VIEWPORT_WIDTH, height: 400 }),
}));

function renderTimeline(overrides: Partial<Parameters<typeof StatusTimeline>[0]> = {}) {
  const series: BandSeries[] = [
    {
      id: 'platform',
      label: 'Platform',
      emphasis: true,
      segments: [{ band: 'healthy', start: START, end: '2026-07-28T12:55:00Z' }],
    },
    {
      id: 'assets',
      label: 'assets',
      segments: [
        { band: 'healthy', start: START, end: '2026-07-28T12:25:00Z' },
        { band: 'error', start: '2026-07-28T12:30:00Z', end: '2026-07-28T12:55:00Z' },
      ],
    },
  ];

  return render(
    <StatusTimeline
      series={series}
      periodSeconds={PERIOD}
      start={START}
      end={END}
      colorForBand={colorForBand}
      ariaLabel="Platform health over the last hour"
      emptyLabel="No health data"
      {...overrides}
    />
  );
}

function bars(container: HTMLElement): SVGRectElement[] {
  return Array.from(container.querySelectorAll('rect'));
}

function barsWithFill(container: HTMLElement, fill: string): SVGRectElement[] {
  return bars(container).filter((bar) => bar.getAttribute('fill') === fill);
}

describe('StatusTimeline', () => {
  describe('accessibility', () => {
    it('exposes the chart as a labelled image', () => {
      renderTimeline();
      expect(
        screen.getByRole('img', { name: 'Platform health over the last hour' })
      ).toBeInTheDocument();
    });

    it('renders an empty state instead of an unlabelled blank chart', () => {
      renderTimeline({ series: [] });
      expect(screen.getByText('No health data')).toBeInTheDocument();
      expect(screen.queryByRole('img')).toBeNull();
    });

    it('renders every row label as text, not only as a colour', () => {
      renderTimeline();
      expect(screen.getByText('Platform')).toBeInTheDocument();
      expect(screen.getByText('assets')).toBeInTheDocument();
    });
  });

  describe('layout', () => {
    it('gives its wrapper an explicit height, because ParentSize cannot', () => {
      // visx's ParentSize renders children inside an absolutely-positioned
      // `inset-0; overflow: hidden` div, so the chart contributes no height to
      // the page. With an auto-height wrapper the whole timeline rendered inside
      // a 0px window — present in the DOM, correctly labelled, and entirely
      // clipped. The wrapper must carry the content-derived height itself.
      const { container } = renderTimeline();
      const wrapper = container.firstElementChild as HTMLElement;
      // 8 top + 18 marker lane + 2 rows x (18 + 4) + 24 bottom = 94.
      expect(wrapper.style.height).toBe('94px');
    });
  });

  describe('segment geometry', () => {
    it('draws one bar per segment plus a track per row', () => {
      const { container } = renderTimeline();
      // 2 tracks + 1 platform segment + 2 assets segments.
      expect(barsWithFill(container, COLORS.healthy)).toHaveLength(2);
      expect(barsWithFill(container, COLORS.error)).toHaveLength(1);
    });

    it('extends a segment by one period because `end` is inclusive', () => {
      /**
       * The single most important assertion here. A run whose start and end are the
       * same timestamp still covers one whole bucket. Treating `end` as exclusive
       * would give it zero width and silently drop the most recent bucket of every
       * row — the bucket an operator is actually looking at.
       */
      const { container } = renderTimeline({
        series: [
          {
            id: 'one',
            label: 'one',
            segments: [{ band: 'error', start: START, end: START }],
          },
        ],
      });

      const bar = barsWithFill(container, COLORS.error)[0];
      const width = Number(bar.getAttribute('width'));

      // One 5-minute bucket is a twelfth of the one-hour window.
      expect(width).toBeCloseTo(INNER_WIDTH / 12, 0);
    });

    it('gives a single-bucket run a clickable width rather than a hairline', () => {
      const { container } = renderTimeline({
        // A 30-day window with 5-minute buckets would otherwise be sub-pixel.
        end: '2026-08-28T12:00:00Z',
        series: [
          { id: 'one', label: 'one', segments: [{ band: 'error', start: START, end: START }] },
        ],
      });
      const width = Number(barsWithFill(container, COLORS.error)[0].getAttribute('width'));
      expect(width).toBeGreaterThanOrEqual(2);
    });

    it('places a later segment to the right of an earlier one', () => {
      const { container } = renderTimeline();
      const healthy = barsWithFill(container, COLORS.healthy);
      const error = barsWithFill(container, COLORS.error)[0];
      const assetsHealthy = healthy[healthy.length - 1];

      expect(Number(error.getAttribute('x'))).toBeGreaterThan(
        Number(assetsHealthy.getAttribute('x'))
      );
    });

    it('aligns identical timestamps across rows at the same x', () => {
      /** Vertical alignment is the entire value of this view — if two rows put the
       * same instant at different x, the "what changed at the same time" reading is
       * wrong and the chart is actively misleading. */
      const { container } = renderTimeline({
        series: [
          { id: 'a', label: 'a', segments: [{ band: 'error', start: START, end: START }] },
          { id: 'b', label: 'b', segments: [{ band: 'degraded', start: START, end: START }] },
        ],
      });

      const a = barsWithFill(container, COLORS.error)[0];
      const b = barsWithFill(container, COLORS.degraded)[0];
      expect(a.getAttribute('x')).toBe(b.getAttribute('x'));
    });

    it('survives a zero-width window without collapsing', () => {
      const { container } = renderTimeline({ end: START });
      expect(container.querySelector('svg')).toBeInTheDocument();
    });
  });

  describe('colours', () => {
    it('resolves fills through the caller-supplied resolver', () => {
      /** The chart module stays domain-agnostic: it has no health vocabulary and no
       * opinion about what `degraded` looks like. */
      const resolver = vi.fn(() => 'rgb(1, 2, 3)');
      const { container } = renderTimeline({ colorForBand: resolver });

      expect(resolver).toHaveBeenCalledWith('healthy');
      expect(resolver).toHaveBeenCalledWith('error');
      expect(barsWithFill(container, 'rgb(1, 2, 3)').length).toBeGreaterThan(0);
    });

    it('falls back rather than throwing on an unknown band key', () => {
      const { container } = renderTimeline({
        series: [
          { id: 'a', label: 'a', segments: [{ band: 'nonsense', start: START, end: START }] },
        ],
      });
      expect(container.querySelector('svg')).toBeInTheDocument();
    });
  });

  describe('markers', () => {
    const markers: TimelineMarker[] = [
      { kind: 'deploy', at: '2026-07-28T12:30:00Z', label: 'ex2-dev-AssetServiceStack' },
      { kind: 'alarm', at: '2026-07-28T12:35:00Z', label: 'ex2-dev-assets-lambda-errors' },
    ];

    it('draws a marker per annotation', () => {
      const { container } = renderTimeline({ markers });
      // Deploys are diamonds (rotated rects), alarms are polygons.
      expect(container.querySelectorAll('polygon')).toHaveLength(1);
      expect(
        bars(container).filter((b) => b.getAttribute('transform') === 'rotate(45)')
      ).toHaveLength(1);
    });

    it('drops a marker with an unparseable timestamp instead of rendering NaN', () => {
      const { container } = renderTimeline({
        markers: [{ kind: 'deploy', at: 'not-a-date', label: 'x' }],
      });
      expect(container.innerHTML).not.toContain('NaN');
    });

    it('renders no marker layer when there are none', () => {
      const { container } = renderTimeline();
      expect(container.querySelectorAll('polygon')).toHaveLength(0);
    });
  });

  describe('interaction', () => {
    it('reports the row and segment on click, for drill-down', async () => {
      const onSelectSegment = vi.fn();
      const user = userEvent.setup();
      const { container } = renderTimeline({ onSelectSegment });

      await user.click(barsWithFill(container, COLORS.error)[0]);

      expect(onSelectSegment).toHaveBeenCalledTimes(1);
      const [rowId, segment] = onSelectSegment.mock.calls[0];
      expect(rowId).toBe('assets');
      expect(segment.band).toBe('error');
    });

    it('is not interactive when no handler is supplied', () => {
      const { container } = renderTimeline();
      // visx Bar supplies its own `visx-bar` class, so assert on the affordance.
      expect(barsWithFill(container, COLORS.error)[0].getAttribute('class')).not.toContain(
        'cursor-pointer'
      );
    });

    it('shows the band and time range on hover', async () => {
      const user = userEvent.setup();
      const { container } = renderTimeline({ formatBand: (band) => `Band: ${band}` });

      await user.hover(barsWithFill(container, COLORS.error)[0]);

      expect(await screen.findByText('Band: error')).toBeInTheDocument();
      // Twice now: once as the row label in the SVG, once in the tooltip header.
      expect(screen.getAllByText('assets')).toHaveLength(2);
    });

    it('shows the marker label on hover', async () => {
      const user = userEvent.setup();
      const { container } = renderTimeline({
        markers: [
          { kind: 'alarm', at: '2026-07-28T12:30:00Z', label: 'errors alarm', detail: 'to ALARM' },
        ],
      });

      const polygon = container.querySelector('polygon');
      await user.hover(polygon as unknown as Element);

      expect(await screen.findByText('errors alarm')).toBeInTheDocument();
      expect(screen.getByText('to ALARM')).toBeInTheDocument();
    });
  });

  describe('markers linked to a row', () => {
    const linked: TimelineMarker = {
      kind: 'alarm',
      at: '2026-07-28T12:35:00Z',
      label: 'ex2-dev-applyembeddedmetadatafn-errors',
      detail: 'to ALARM',
      subject: 'assets',
    };

    function laneMarker(container: HTMLElement): SVGGElement {
      return container.querySelector('g[tabindex="0"][aria-label^="ex2-dev-apply"]') as SVGGElement;
    }

    it('draws the glyph on its row as well as in the lane', () => {
      const { container } = renderTimeline({ markers: [linked] });
      const glyphs = screen.getAllByTestId('marker-row-glyph');
      expect(glyphs).toHaveLength(1);
      expect(glyphs[0].getAttribute('data-subject')).toBe('assets');
      // Lane glyph + row glyph.
      expect(container.querySelectorAll('polygon')).toHaveLength(2);
    });

    it('places the row glyph at the marker time and on the row, above the strips', () => {
      const { container } = renderTimeline({ markers: [linked] });
      const glyph = screen.getByTestId('marker-row-glyph');
      // The transform sits on the glyph's wrapper, which also carries the hit area.
      const [x] = (glyph.parentElement?.getAttribute('transform') ?? '')
        .match(/translate\(([-\d.]+)/)!
        .slice(1)
        .map(Number);
      // 35 of 60 minutes across the plot.
      expect(x).toBeCloseTo((35 / 60) * INNER_WIDTH, 0);
      // Later in document order than every strip, so no segment paints over it.
      const strips = barsWithFill(container, COLORS.error);
      expect(
        strips.every(
          (strip) => strip.compareDocumentPosition(glyph) & Node.DOCUMENT_POSITION_FOLLOWING
        )
      ).toBe(true);
    });

    it('hovering the glyph on the row shows the alarm, not the segment under it', async () => {
      const user = userEvent.setup();
      renderTimeline({ markers: [linked] });
      await user.hover(screen.getByTestId('marker-row-glyph'));
      expect(await screen.findByText(linked.label)).toBeInTheDocument();
      expect(screen.queryByText('error')).toBeNull();
    });

    it('clicking the glyph on the row drills via the marker, not the segment', async () => {
      const user = userEvent.setup();
      const onSelectMarker = vi.fn();
      const onSelectSegment = vi.fn();
      renderTimeline({ markers: [linked], onSelectMarker, onSelectSegment });
      await user.click(screen.getByTestId('marker-row-glyph'));
      expect(onSelectMarker).toHaveBeenCalledWith('assets', linked);
      expect(onSelectSegment).not.toHaveBeenCalled();
    });

    it('a focused marker draws a visible ring', () => {
      const { container } = renderTimeline({ markers: [linked] });
      expect(screen.queryByTestId('marker-focus-ring')).toBeNull();
      act(() => laneMarker(container).focus());
      expect(screen.getByTestId('marker-focus-ring')).toBeInTheDocument();
      act(() => laneMarker(container).blur());
      expect(screen.queryByTestId('marker-focus-ring')).toBeNull();
    });

    it('names the row in its accessible name and tooltip', async () => {
      const user = userEvent.setup();
      const { container } = renderTimeline({ markers: [linked] });
      const marker = laneMarker(container);
      expect(marker.getAttribute('aria-label')).toContain(', assets, ');

      await user.hover(marker);
      expect(await screen.findByText('to ALARM')).toBeInTheDocument();
      // Row label in the gutter plus the tooltip line.
      expect(screen.getAllByText('assets')).toHaveLength(2);
    });

    it('outlines the linked row while hovered or focused, and clears after', async () => {
      const user = userEvent.setup();
      const { container } = renderTimeline({ markers: [linked] });
      expect(screen.queryByTestId('linked-row-outline')).toBeNull();

      await user.hover(laneMarker(container));
      expect(screen.getByTestId('linked-row-outline')).toBeInTheDocument();
      await user.unhover(laneMarker(container));
      expect(screen.queryByTestId('linked-row-outline')).toBeNull();

      laneMarker(container).focus();
      expect(await screen.findByTestId('linked-row-outline')).toBeInTheDocument();
    });

    it('drills into the row on click, Enter or Space when a handler is supplied', async () => {
      const onSelectMarker = vi.fn();
      const user = userEvent.setup();
      const { container } = renderTimeline({ markers: [linked], onSelectMarker });
      const marker = laneMarker(container);
      expect(marker.getAttribute('role')).toBe('button');

      await user.click(marker);
      marker.focus();
      await user.keyboard('{Enter}');
      await user.keyboard(' ');

      expect(onSelectMarker).toHaveBeenCalledTimes(3);
      expect(onSelectMarker).toHaveBeenCalledWith('assets', linked);
    });

    it('stays informational without a handler', () => {
      const { container } = renderTimeline({ markers: [linked] });
      expect(laneMarker(container).getAttribute('role')).toBe('img');
    });

    it('treats a subject with no row on the chart as unattributed', async () => {
      const onSelectMarker = vi.fn();
      const user = userEvent.setup();
      const { container } = renderTimeline({
        markers: [{ ...linked, subject: 'not-a-row' }],
        onSelectMarker,
      });
      expect(screen.queryByTestId('marker-row-glyph')).toBeNull();
      const marker = laneMarker(container);
      expect(marker.getAttribute('role')).toBe('img');
      expect(marker.getAttribute('aria-label')).not.toContain('not-a-row');
      await user.click(marker);
      expect(onSelectMarker).not.toHaveBeenCalled();
    });

    it('leaves unattributed markers exactly as before', () => {
      const { container } = renderTimeline({
        markers: [{ kind: 'alarm', at: linked.at, label: 'x' }],
      });
      expect(container.querySelectorAll('polygon')).toHaveLength(1);
      expect(screen.queryByTestId('marker-row-glyph')).toBeNull();
    });
  });
});

describe('StatusTimeline brush-to-zoom', () => {
  // jsdom lays nothing out, so the container's left edge is 0 and plot x is
  // clientX - 96 (the label gutter). INNER_WIDTH px spans the hour.
  const GUTTER = VIEWPORT_WIDTH - INNER_WIDTH - 12;
  const at = (fraction: number) => GUTTER + fraction * INNER_WIDTH;
  const container = () => screen.getByRole('img').parentElement as HTMLElement;

  it('drag reports the selected range in time', () => {
    const onBrush = vi.fn();
    renderTimeline({ onBrush });
    const target = container();
    fireEvent.pointerDown(target, { pointerId: 1, isPrimary: true, button: 0, clientX: at(0.25) });
    fireEvent.pointerMove(target, { pointerId: 1, clientX: at(0.5) });
    expect(screen.getByTestId('brush-selection')).toBeInTheDocument();
    fireEvent.pointerUp(target, { pointerId: 1, clientX: at(0.75) });

    expect(onBrush).toHaveBeenCalledTimes(1);
    const [start, end] = onBrush.mock.calls[0] as [Date, Date];
    expect(start.toISOString()).toBe('2026-07-28T12:15:00.000Z');
    expect(end.toISOString()).toBe('2026-07-28T12:45:00.000Z');
    expect(screen.queryByTestId('brush-selection')).toBeNull();
  });

  it('a press without movement is still a click on the segment, not a zoom', async () => {
    const onBrush = vi.fn();
    const onSelectSegment = vi.fn();
    renderTimeline({ onBrush, onSelectSegment });
    const target = container();
    const segment = screen.getAllByRole('button')[0];
    fireEvent.pointerDown(target, { pointerId: 1, isPrimary: true, button: 0, clientX: at(0.1) });
    fireEvent.pointerMove(target, { pointerId: 1, clientX: at(0.1) + 2 });
    fireEvent.pointerUp(target, { pointerId: 1, clientX: at(0.1) + 2 });
    fireEvent.click(segment);

    expect(onBrush).not.toHaveBeenCalled();
    expect(onSelectSegment).toHaveBeenCalledTimes(1);
  });

  it('the click that ends a drag does not also drill into a segment', () => {
    const onBrush = vi.fn();
    const onSelectSegment = vi.fn();
    renderTimeline({ onBrush, onSelectSegment });
    const target = container();
    const segment = screen.getAllByRole('button')[0];
    fireEvent.pointerDown(target, { pointerId: 1, isPrimary: true, button: 0, clientX: at(0.1) });
    fireEvent.pointerMove(target, { pointerId: 1, clientX: at(0.4) });
    fireEvent.pointerUp(target, { pointerId: 1, clientX: at(0.4) });
    fireEvent.click(segment);

    expect(onBrush).toHaveBeenCalledTimes(1);
    expect(onSelectSegment).not.toHaveBeenCalled();
  });

  it('Escape cancels a drag in progress', () => {
    const onBrush = vi.fn();
    renderTimeline({ onBrush });
    const target = container();
    fireEvent.pointerDown(target, { pointerId: 1, isPrimary: true, button: 0, clientX: at(0.1) });
    fireEvent.pointerMove(target, { pointerId: 1, clientX: at(0.4) });
    fireEvent.keyDown(target, { key: 'Escape' });
    fireEvent.pointerUp(target, { pointerId: 1, clientX: at(0.4) });

    expect(onBrush).not.toHaveBeenCalled();
    expect(screen.queryByTestId('brush-selection')).toBeNull();
  });

  it('without onBrush, dragging does nothing', () => {
    renderTimeline();
    const target = container();
    fireEvent.pointerDown(target, { pointerId: 1, isPrimary: true, button: 0, clientX: at(0.1) });
    fireEvent.pointerMove(target, { pointerId: 1, clientX: at(0.4) });
    expect(screen.queryByTestId('brush-selection')).toBeNull();
  });
});

describe('StatusTimeline tooltip placement', () => {
  it('is absolutely positioned, so it appears at the pointer rather than at the end of the page', async () => {
    const user = userEvent.setup();
    renderTimeline({ onSelectSegment: vi.fn() });
    await user.hover(screen.getAllByRole('button')[0]);
    const tooltip = document.body.querySelector('.surface-elevated-backdrop') as HTMLElement;
    expect(tooltip).not.toBeNull();
    expect(tooltip.style.position).toBe('absolute');
  });
});
