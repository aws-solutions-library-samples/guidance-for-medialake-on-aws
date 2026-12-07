/**
 * KnnStatsPanel — the visualized k-NN read on the OpenSearch console.
 *
 * The logic worth pinning is the parsing: the plugin reports per node, so the panel
 * sums the counters into a cluster view and derives a hit ratio; and it must not
 * fetch until the operator presses Load (the console's deliberate no-auto-query
 * posture). The raw preset execution is mocked; these assert on what the panel makes
 * of the response.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

const mockT = (key: string) => key;

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/shared/utils/fieldValue', () => ({ formatBytes: (n: number) => `${n}B` }));
vi.mock('@/shared/utils/format', () => ({ formatNumber: (n: number) => String(n) }));

// One mutate spy shared by both preset hooks; the panel calls two independent
// instances of useRunPresetTool, so each render returns a fresh object whose data is
// driven by the queued responses.
const mutate = vi.fn();
let statsData: unknown;
let indexesData: unknown;
let call = 0;

vi.mock('../api', () => ({
  useRunPresetTool: () => {
    // First instance in render order is stats, second is indexes.
    const which = call % 2 === 0 ? 'stats' : 'indexes';
    call += 1;
    return {
      mutate,
      isPending: false,
      isError: false,
      data: which === 'stats' ? statsData : indexesData,
    };
  },
}));

import { KnnStatsPanel } from '../components/KnnStatsPanel';

describe('KnnStatsPanel', () => {
  it('does not fetch until Load is pressed', () => {
    call = 0;
    statsData = undefined;
    indexesData = undefined;
    render(<KnnStatsPanel />);
    expect(mutate).not.toHaveBeenCalled();
    expect(screen.getByText('SERVICE_CONSOLE.KNN.IDLE')).toBeInTheDocument();
  });

  it('runs both presets on Load', async () => {
    call = 0;
    statsData = undefined;
    indexesData = undefined;
    const user = userEvent.setup();
    render(<KnnStatsPanel />);
    await user.click(screen.getByRole('button', { name: /KNN.LOAD/ }));
    // knn_stats and knn_indexes.
    expect(mutate).toHaveBeenCalledWith({ toolId: 'knn_stats' });
    expect(mutate).toHaveBeenCalledWith({ toolId: 'knn_indexes' });
  });

  it('sums per-node counters and derives the hit ratio', async () => {
    call = 0;
    statsData = {
      ok: true,
      result: {
        nodes: {
          n1: { graph_memory_usage: 100, hit_count: 8, miss_count: 2 },
          n2: { graph_memory_usage: 50, hit_count: 0, miss_count: 0 },
        },
      },
    };
    indexesData = { ok: true, result: { indices: [] } };

    const user = userEvent.setup();
    render(<KnnStatsPanel />);
    await user.click(screen.getByRole('button', { name: /KNN.LOAD/ }));

    // 100 + 50 summed bytes, via the mocked formatBytes.
    expect(screen.getByText('150B')).toBeInTheDocument();
    // 8 hits / 10 total = 80.0%.
    expect(screen.getByText('80.0%')).toBeInTheDocument();
  });

  it('renders the vector index table rows', async () => {
    call = 0;
    statsData = { ok: true, result: { nodes: {} } };
    indexesData = {
      ok: true,
      result: {
        indices: [
          { index: 'vec-osm-0001-r001', health: 'green', 'docs.count': 42, 'store.size': 1024 },
        ],
      },
    };

    const user = userEvent.setup();
    render(<KnnStatsPanel />);
    await user.click(screen.getByRole('button', { name: /KNN.LOAD/ }));

    expect(screen.getByText('vec-osm-0001-r001')).toBeInTheDocument();
    expect(screen.getByText('42')).toBeInTheDocument();
    expect(screen.getByText('1024B')).toBeInTheDocument();
  });
});
