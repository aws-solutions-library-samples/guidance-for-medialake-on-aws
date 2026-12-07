/**
 * ServiceQueuesPanel — one card per queue with its dead-letter queue.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { ServiceQueueSeries } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts && 'name' in opts ? `${key}:${opts.name}` : key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

const panels: Array<{
  title: string;
  metrics: string[];
  labels: string[];
  colors: (string | undefined)[];
}> = [];
vi.mock('../components/MetricPanel', () => ({
  MetricPanel: (props: {
    title: string;
    metrics: string[];
    series: { metric: string; label: string; color?: string }[];
  }) => {
    const plotted = props.series.filter((s) => props.metrics.includes(s.metric));
    panels.push({
      title: props.title,
      metrics: props.metrics,
      labels: plotted.map((s) => s.label),
      colors: plotted.map((s) => s.color),
    });
    return <div data-testid="panel" />;
  },
}));

import userEvent from '@testing-library/user-event';
import { seriesColor } from '@/shared/components/charts';
import { ServiceQueuesPanel } from '../components/ServiceQueuesPanel';

const series = (points: number) => [
  { metric: 'depth', label: 'Depth', unit: 'Count', datapoints: [{ t: 'x', v: points }] },
  { metric: 'oldestAge', label: 'Oldest', unit: 'Seconds', datapoints: [{ t: 'x', v: points }] },
];

const QUEUES: ServiceQueueSeries[] = [
  { name: 'x2-dev-assets-index', role: 'main', series: series(1) },
  {
    name: 'x2-dev-assets-index-dlq',
    role: 'dlq',
    replayTarget: 'x2-dev-assets-index',
    series: series(2),
  },
  { name: 'x2-dev-assets-worker-dlq', role: 'dlq', replayTarget: '', series: series(3) },
];

describe('ServiceQueuesPanel', () => {
  it('renders one card per queue-and-DLQ pair, plus failure destinations', () => {
    panels.length = 0;
    render(<ServiceQueuesPanel queues={QUEUES} isLoading={false} isError={false} />);
    // Two cards: the pair and the standalone Lambda failure destination.
    expect(screen.getAllByRole('heading', { level: 3 })).toHaveLength(2);
    expect(screen.getByText('assets-index')).toHaveAttribute('title', 'x2-dev-assets-index');
    expect(
      screen.getByText('PLATFORM_OBSERVABILITY.QUEUES.WITH_DLQ:assets-index-dlq')
    ).toBeTruthy();
    expect(screen.getByText('PLATFORM_OBSERVABILITY.QUEUES.FAILURE_DESTINATION')).toBeTruthy();
  });

  it('plots the DLQ as a second line on its queue’s charts', () => {
    panels.length = 0;
    render(<ServiceQueuesPanel queues={QUEUES} isLoading={false} isError={false} />);
    const depth = panels.find((p) => p.title === 'PLATFORM_OBSERVABILITY.SERVICE.QUEUE_DEPTH');
    expect(depth?.labels).toEqual([
      'PLATFORM_OBSERVABILITY.QUEUES.WAITING',
      'PLATFORM_OBSERVABILITY.QUEUES.FAILED',
    ]);
  });

  it('draws a Lambda failure destination’s line in the dead-letter colour', () => {
    panels.length = 0;
    render(<ServiceQueuesPanel queues={[QUEUES[2]]} isLoading={false} isError={false} />);
    const depth = panels.find((p) => p.title === 'PLATFORM_OBSERVABILITY.SERVICE.QUEUE_DEPTH');
    expect(depth?.labels).toEqual(['PLATFORM_OBSERVABILITY.QUEUES.FAILED']);
    expect(depth?.colors).toEqual([seriesColor(1)]);
  });

  it('collapses cards with no traffic in the window, sorts them last, and opens on demand', async () => {
    panels.length = 0;
    const quiet: ServiceQueueSeries = {
      name: 'x2-dev-assets-aaa-quiet',
      role: 'main',
      series: series(0),
    };
    render(<ServiceQueuesPanel queues={[quiet, QUEUES[2]]} isLoading={false} isError={false} />);
    const toggles = screen.getAllByRole('button');
    // Busy card first and open; quiet card last and closed.
    expect(toggles[0]).toHaveAttribute('aria-expanded', 'true');
    expect(toggles[1]).toHaveAttribute('aria-expanded', 'false');
    expect(toggles[1].textContent).toContain('PLATFORM_OBSERVABILITY.SERVICE.NO_TRAFFIC');
    expect(panels).toHaveLength(2);
    await userEvent.click(toggles[1]);
    expect(toggles[1]).toHaveAttribute('aria-expanded', 'true');
    expect(panels.length).toBeGreaterThan(2);
  });

  it('gives a runtime pipeline one card with its step DLQ as a third line', () => {
    panels.length = 0;
    const pipe = 'x2-dev-pipe-Default-Image-Pipeline-aec883affd6b';
    render(
      <ServiceQueuesPanel
        queues={[
          { name: `${pipe}-trigger`, role: 'main', series: series(1) },
          {
            name: `${pipe}-trigger-dlq`,
            role: 'dlq',
            replayTarget: `${pipe}-trigger`,
            series: series(1),
          },
          {
            name: `${pipe}-step-dlq`,
            role: 'dlq',
            replayTarget: `${pipe}-step-dlq`,
            series: series(1),
          },
        ]}
        isLoading={false}
        isError={false}
      />
    );
    expect(screen.getAllByRole('heading', { level: 3 })).toHaveLength(1);
    expect(screen.getByText('Default-Image-Pipeline')).toBeTruthy();
    const depth = panels.find((p) => p.title === 'PLATFORM_OBSERVABILITY.SERVICE.QUEUE_DEPTH');
    expect(depth?.labels).toEqual([
      'PLATFORM_OBSERVABILITY.QUEUES.WAITING',
      'PLATFORM_OBSERVABILITY.QUEUES.FAILED',
      'PLATFORM_OBSERVABILITY.QUEUES.STEP_FAILED',
    ]);
  });
});
