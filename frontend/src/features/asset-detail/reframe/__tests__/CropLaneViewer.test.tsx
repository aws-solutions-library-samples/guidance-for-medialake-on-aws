/**
 * A selected crop-plan segment shows its box on the player, following the playhead span by
 * span; any other selection, or none, shows nothing.
 */
import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const state = vi.hoisted(() => ({
  selection: null as null | { assetId: string; barId: string; segmentId: string },
  bars: [] as { id: string; namespace: string; alias: string; version: number }[],
  rows: [] as { id: string; startMs: number; endMs: number; payload: Record<string, unknown> }[],
  timeSeconds: 0,
  laneArgs: [] as unknown[][],
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) => `${key} ${JSON.stringify(opts ?? {})}`,
  }),
}));
vi.mock('../../store', () => ({ useSelectedMarker: () => state.selection }));
vi.mock('../../store/detailPlayerTimeStore', () => ({
  useDetailPlayerCurrentTime: () => state.timeSeconds,
}));
vi.mock('../../api/segments', () => ({
  useMarkerBars: () => ({ data: state.bars }),
  useNamespaceSegments: (...args: unknown[]) => {
    state.laneArgs.push(args);
    return { data: { pages: [{ items: state.rows }] } };
  },
  segmentsFromPages: (data: { pages: { items: unknown[] }[] } | undefined) =>
    data?.pages.flatMap((p) => p.items) ?? [],
}));

import { CropLaneViewer } from '../CropLaneViewer';

const realObserver = globalThis.ResizeObserver;
beforeEach(() => {
  globalThis.ResizeObserver = class {
    constructor(private readonly callback: (entries: unknown[], observer: unknown) => void) {}
    observe(target: Element) {
      this.callback(
        [{ target, contentRect: { width: 640, height: 360 } } as unknown as ResizeObserverEntry],
        this as unknown as ResizeObserver
      );
    }
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
  state.selection = { assetId: 'a1', barId: 'bar-crop', segmentId: 's2' };
  state.bars = [
    { id: 'bar-crop', namespace: 'reframe.crop.9x16', alias: 'production', version: 6 },
    { id: 'bar-transcript', namespace: 'audio.transcript', alias: 'production', version: 1 },
  ];
  const row = (id: string, startMs: number, endMs: number, cropX: number) => ({
    id,
    startMs,
    endMs,
    payload: {
      cropX,
      cropY: 0,
      cropWidth: 404,
      cropHeight: 720,
      sourceWidth: 1280,
      sourceHeight: 720,
      cropSource: 'inference',
    },
  });
  state.rows = [row('s1', 0, 2000, 420), row('s2', 2000, 10000, 144)];
  state.timeSeconds = 0;
  state.laneArgs = [];
});
afterEach(() => {
  globalThis.ResizeObserver = realObserver;
});

/** The box's left edge in container pixels: 640 / 1280 = 0.5 scale. */
function boxLeft(): string {
  return (screen.getByTestId('crop-box') as HTMLElement).style.left;
}

describe('CropLaneViewer', () => {
  it('draws the selected lane, read-only, at the span under the playhead', () => {
    state.timeSeconds = 5;
    render(<CropLaneViewer assetId="a1" />);
    expect(screen.getByTestId('crop-lane-viewer')).toBeInTheDocument();
    expect(screen.getByTestId('crop-box')).toHaveAttribute('aria-readonly', 'true');
    expect(boxLeft()).toBe('72px');
    expect(screen.getByTestId('crop-box').getAttribute('aria-label')).toContain('"index":2');
    expect(state.laneArgs[0]).toEqual([
      'a1',
      'reframe.crop.9x16',
      'production',
      { enabled: true, autoFetchAll: true },
    ]);
  });

  it('follows the playhead into another span', () => {
    state.timeSeconds = 1;
    render(<CropLaneViewer assetId="a1" />);
    expect(boxLeft()).toBe('210px');
  });

  it('shows nothing for a selection on another lane', () => {
    state.selection = { assetId: 'a1', barId: 'bar-transcript', segmentId: 't1' };
    const { container } = render(<CropLaneViewer assetId="a1" />);
    expect(container).toBeEmptyDOMElement();
    expect(state.laneArgs[0]?.[3]).toEqual({ enabled: false, autoFetchAll: true });
  });

  it('shows nothing with no selection', () => {
    state.selection = null;
    const { container } = render(<CropLaneViewer assetId="a1" />);
    expect(container).toBeEmptyDOMElement();
  });
});
