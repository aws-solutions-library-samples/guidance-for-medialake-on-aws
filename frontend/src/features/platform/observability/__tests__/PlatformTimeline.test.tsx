/**
 * PlatformTimeline — alarm markers link to the service row whose alarm fired.
 *
 * The chart's own geometry is covered by StatusTimeline's suite. What matters here
 * is the wiring from the markers payload: the backend's `subject` (the alarm's
 * `medialake:domain` tag) must reach the chart, the rollup row must never be a
 * subject, and activating a linked marker must drill into that domain at the
 * marker's instant — the same route a click on a segment takes.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@visx/responsive', () => ({
  ParentSize: ({ children }: { children: (size: { width: number; height: number }) => unknown }) =>
    children({ width: 1000, height: 400 }),
}));

const START = '2026-07-28T12:00:00Z';
const END = '2026-07-28T13:00:00Z';
const ALARM_AT = '2026-07-28T12:35:00Z';

const useTimelineMarkers = vi.fn();
vi.mock('../api', () => ({
  useTimeline: () => ({
    isLoading: false,
    isFetching: false,
    isError: false,
    data: {
      window: '1h',
      periodSeconds: 300,
      start: START,
      end: END,
      buckets: [],
      observedAt: END,
      rows: [
        { id: 'platform', current: 'error', issues: [], segments: [] },
        {
          id: 'assets',
          current: 'error',
          issues: [],
          segments: [{ band: 'error', start: START, end: '2026-07-28T12:55:00Z', buckets: 12 }],
        },
      ],
    },
  }),
  useTimelineMarkers: () => useTimelineMarkers(),
  useRefreshObservability: () => vi.fn(),
}));

import { PlatformTimeline } from '../components/PlatformTimeline';

function marker(subject: string) {
  return {
    kind: 'alarm',
    at: ALARM_AT,
    label: 'ex2-dev-applyembeddedmetadatafn-errors',
    detail: 'Alarm updated from OK to ALARM',
    subject,
  };
}

function laneMarker(container: HTMLElement): SVGGElement {
  return container.querySelector('g[tabindex="0"][aria-label^="ex2-dev-apply"]') as SVGGElement;
}

describe('PlatformTimeline alarm markers', () => {
  it('draws an attributed alarm on its service row and drills into it', async () => {
    useTimelineMarkers.mockReturnValue({ data: { markers: [marker('assets')] } });
    const onSelectDomain = vi.fn();
    const user = userEvent.setup();
    const { container } = render(
      <PlatformTimeline
        window="1h"
        baseWindow="1h"
        onSpanChange={vi.fn()}
        onWindowChange={vi.fn()}
        onSelectDomain={onSelectDomain}
      />
    );

    const glyph = screen.getByTestId('marker-row-glyph');
    expect(glyph.getAttribute('data-subject')).toBe('assets');

    await user.click(laneMarker(container));
    expect(onSelectDomain).toHaveBeenCalledWith('assets', ALARM_AT);
  });

  it('never attributes a marker to the platform rollup row', async () => {
    useTimelineMarkers.mockReturnValue({ data: { markers: [marker('platform')] } });
    const onSelectDomain = vi.fn();
    const user = userEvent.setup();
    const { container } = render(
      <PlatformTimeline
        window="1h"
        baseWindow="1h"
        onSpanChange={vi.fn()}
        onWindowChange={vi.fn()}
        onSelectDomain={onSelectDomain}
      />
    );

    expect(screen.queryByTestId('marker-row-glyph')).toBeNull();
    await user.click(laneMarker(container));
    expect(onSelectDomain).not.toHaveBeenCalled();
  });

  it('keeps an unattributed alarm in the lane only', () => {
    useTimelineMarkers.mockReturnValue({ data: { markers: [marker('')] } });
    const { container } = render(
      <PlatformTimeline
        window="1h"
        baseWindow="1h"
        onSpanChange={vi.fn()}
        onWindowChange={vi.fn()}
      />
    );
    expect(screen.queryByTestId('marker-row-glyph')).toBeNull();
    expect(laneMarker(container).getAttribute('role')).toBe('img');
  });

  it('renders the bands while markers are still loading', () => {
    useTimelineMarkers.mockReturnValue({ data: undefined });
    render(
      <PlatformTimeline
        window="1h"
        baseWindow="1h"
        onSpanChange={vi.fn()}
        onWindowChange={vi.fn()}
      />
    );
    expect(screen.getByRole('img', { name: 'PLATFORM_OBSERVABILITY.TIMELINE.ARIA' })).toBeTruthy();
  });
});

describe('PlatformTimeline zoom', () => {
  it('zoom in turns the window into a narrower range', async () => {
    useTimelineMarkers.mockReturnValue({ data: { markers: [] } });
    const onSpanChange = vi.fn();
    render(
      <PlatformTimeline
        window="24h"
        baseWindow="24h"
        onSpanChange={onSpanChange}
        onWindowChange={vi.fn()}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: 'PLATFORM_OBSERVABILITY.ZOOM.IN' }));
    const [span] = onSpanChange.mock.calls[0] as [string];
    const [, from, to] = /^range:(\d+)-(\d+)$/.exec(span)!.map(Number);
    expect(to - from).toBe(12 * 3600);
  });

  it('while zoomed, no window button is selected and Reset returns to the base window', async () => {
    useTimelineMarkers.mockReturnValue({ data: { markers: [] } });
    const onWindowChange = vi.fn();
    const now = Math.floor(Date.now() / 1000);
    render(
      <PlatformTimeline
        window={`range:${now - 7200}-${now - 3600}`}
        baseWindow="7d"
        onSpanChange={vi.fn()}
        onWindowChange={onWindowChange}
      />
    );
    const group = screen.getByRole('group', { name: 'PLATFORM_OBSERVABILITY.WINDOW.LABEL' });
    for (const toggle of group.querySelectorAll('button')) {
      expect(toggle).toHaveAttribute('aria-pressed', 'false');
    }
    await userEvent.click(
      screen.getByRole('button', { name: /PLATFORM_OBSERVABILITY.ZOOM.RESET/ })
    );
    expect(onWindowChange).toHaveBeenCalledWith('7d');
  });

  it('"Later" is disabled when the span already ends now', () => {
    useTimelineMarkers.mockReturnValue({ data: { markers: [] } });
    render(
      <PlatformTimeline
        window="1h"
        baseWindow="1h"
        onSpanChange={vi.fn()}
        onWindowChange={vi.fn()}
      />
    );
    expect(
      screen.getByRole('button', { name: 'PLATFORM_OBSERVABILITY.ZOOM.LATER' })
    ).toBeDisabled();
  });
});
