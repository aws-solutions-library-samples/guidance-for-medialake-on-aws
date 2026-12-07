/**
 * Widget Content Flow Regression Tests (content display rules)
 *
 * Verifies that widgets with more rows than fit the available height flow
 * content horizontally (multi-row, left-to-right, column flow with a visible
 * horizontal scrollbar) instead of clipping the lower rows. Covers
 * WidgetContentGrid itself plus the FavoritesWidget and WorkflowStatusWidget
 * conversions (Comment 5).
 */

import '@testing-library/jest-dom';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

// ResizeObserver mock that lets tests drive the observed height

type ROCallback = (entries: ResizeObserverEntry[], observer: ResizeObserver) => void;
const observers: Array<{ callback: ROCallback; target: Element | null }> = [];

class ControllableResizeObserver implements ResizeObserver {
  private entry: { callback: ROCallback; target: Element | null };
  constructor(callback: ROCallback) {
    this.entry = { callback, target: null };
    observers.push(this.entry);
  }
  observe(target: Element): void {
    this.entry.target = target;
  }
  unobserve(): void {}
  disconnect(): void {
    const idx = observers.indexOf(this.entry);
    if (idx >= 0) observers.splice(idx, 1);
  }
}

function fireResize(height: number) {
  act(() => {
    for (const { callback, target } of observers) {
      if (!target) continue;
      callback(
        [{ target, contentRect: { height, width: 400 } } as unknown as ResizeObserverEntry],
        undefined as unknown as ResizeObserver
      );
    }
  });
}

// Mocks

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) => {
      if (opts) return `${key}:${JSON.stringify(opts)}`;
      return key;
    },
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
}));

const { mockUseExecutionsInfinite } = vi.hoisted(() => ({
  mockUseExecutionsInfinite: vi.fn(),
}));

vi.mock('@/features/pipelines/api/executions', () => ({
  executionKeys: {
    all: ['executions'],
    lists: () => ['executions', 'list'],
    details: () => ['executions', 'detail'],
    detail: (id: string) => ['executions', 'detail', id],
  },
  useExecutionsInfinite: mockUseExecutionsInfinite,
}));

vi.mock('@/features/pipelines', () => ({
  useExecutionWebSocket: vi.fn(() => ({
    isConnected: true,
    status: 'live',
    refetching: false,
    showPausedIndicator: false,
  })),
  StatusPill: ({ status }: { status: string }) => <span data-testid="status-pill">{status}</span>,
  PlaybackCoverageBadge: ({ terminal }: { terminal: boolean }) => (
    <span data-testid="playback-coverage">{terminal ? 'terminal' : 'active'}</span>
  ),
  isRunTerminal: (run: { status?: string }) =>
    ['succeeded', 'failed', 'timed_out', 'aborted', 'cached'].includes(run.status ?? ''),
}));

vi.mock('@/features/pipelines/components/execution-columns', () => ({
  formatDuration: (s?: number) => (s != null ? `${s}s` : '—'),
}));

vi.mock('@/shared/utils/format', () => ({
  formatDateTime: (d: string) => d,
}));

vi.mock('@/shared/utils', () => ({
  formatDate: (d: string) => d,
}));

const { mockApiGet } = vi.hoisted(() => ({ mockApiGet: vi.fn() }));
// Partial mock: FavoritesWidget now pulls the cards barrel into the graph,
// which needs the real `createQueryKeys` (and friends) from this module. Only
// the transport is stubbed.
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: { get: mockApiGet },
    ApiError: { isApiError: () => false },
  };
});

vi.mock('../hooks/useWidgetConfig', () => ({
  useWidgetConfig: () => ({
    filters: {},
    getFilter: (key: string) => (key === 'maxItems' ? 20 : undefined),
    filterSchema: undefined,
  }),
}));

const mockAssetNames = { current: new Map<string, { displayName: string }>() };

vi.mock('../hooks/useFavoriteEnrichment', () => ({
  useFavoriteEnrichment: () => ({ byItemId: new Map(), isEnriching: false }),
  // WorkflowStatusWidget resolves object names through this one.
  useAssetDisplayEnrichment: () => ({
    byItemId: mockAssetNames.current,
    notFoundIds: new Set(),
    unavailableIds: new Set(),
    isEnriching: false,
  }),
}));

const manyFavorites = Array.from({ length: 12 }, (_, i) => ({
  favoriteId: `fav-${i}`,
  itemId: `item-${i}`,
  itemType: 'asset' as const,
  addedAt: `2026-07-0${(i % 9) + 1}T10:00:00Z`,
  metadata: { note: `Favorite ${i}` },
}));

vi.mock('@/features/me/api/meHooks', () => ({
  useFavorites: vi.fn(() => ({
    data: manyFavorites,
    isLoading: false,
    isError: false,
    refetch: vi.fn(),
  })),
}));

// Imports (after mocks)

import { WidgetContentGrid } from '../components/WidgetContentGrid';
import { FavoritesWidget } from '../components/widgets/FavoritesWidget';
import { WorkflowStatusWidget } from '../components/widgets/WorkflowStatusWidget';

// Helpers

function createWrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
  };
}

/** The horizontal-flow scroll container rendered by WidgetContentGrid. */
function getFlowContainer(container: HTMLElement): HTMLElement {
  const el = container.querySelector('.widget-scrollbar-visible');
  expect(el).not.toBeNull();
  return el as HTMLElement;
}

const savedRO = globalThis.ResizeObserver;

beforeEach(() => {
  observers.length = 0;
  globalThis.ResizeObserver = ControllableResizeObserver as unknown as typeof ResizeObserver;
});

afterEach(() => {
  globalThis.ResizeObserver = savedRO;
  vi.clearAllMocks();
});

// Tests

describe('WidgetContentGrid — horizontal flow', () => {
  it('computes row count from available height and flows columns horizontally', () => {
    const { container } = render(
      <WidgetContentGrid cardHeight={44} gap={8}>
        {Array.from({ length: 10 }, (_, i) => (
          <div key={i} data-testid="grid-item">
            Item {i}
          </div>
        ))}
      </WidgetContentGrid>
    );

    // Rows are laid out inside the grid's 16px padding, so the usable height is
    // (observed - 32): floor((190 - 32 + 8) / (44 + 8)) = 3.
    fireResize(190);

    const flow = getFlowContainer(container);
    expect(flow.style.gridAutoFlow).toBe('column');
    expect(flow.style.gridTemplateRows).toBe('repeat(3, minmax(0, 44px))');
    expect(flow.className).toContain('overflow-x-auto');
    expect(flow.className).toContain('overflow-y-hidden');
    // All 10 items are rendered — none clipped out of the DOM.
    expect(screen.getAllByTestId('grid-item')).toHaveLength(10);
  });

  it('excludes its own padding from the row math', () => {
    const { container } = render(
      <WidgetContentGrid cardHeight={44} gap={8}>
        {Array.from({ length: 10 }, (_, i) => (
          <div key={i} data-testid="grid-item">
            Item {i}
          </div>
        ))}
      </WidgetContentGrid>
    );

    // Regression: measuring the OUTER height fit 3 rows here
    // (floor((150 + 8) / 52) = 3) but only 118px of content box was available,
    // so the third row was cut off by `overflow-hidden`. 2 rows is correct.
    fireResize(150);

    expect(getFlowContainer(container).style.gridTemplateRows).toBe('repeat(2, minmax(0, 44px))');
  });

  it('lets a row shrink rather than overflow when the widget is shorter than one card', () => {
    const { container } = render(
      <WidgetContentGrid cardHeight={144} gap={12}>
        <div data-testid="grid-item">Only item</div>
      </WidgetContentGrid>
    );

    fireResize(80);

    // Always at least one row, and `minmax(0, …)` lets it compress instead of
    // spilling past the clipped container.
    expect(getFlowContainer(container).style.gridTemplateRows).toBe('repeat(1, minmax(0, 144px))');
  });
});

describe('FavoritesWidget — horizontal flow (Comment 5)', () => {
  it('renders more favorites than fit one column inside the horizontal-flow grid', () => {
    const { container } = render(<FavoritesWidget widgetId="w-fav-1" />, {
      wrapper: createWrapper(),
    });

    // Cells are card + caption (144px) with a 12px gap:
    // floor((350 - 32 + 12) / (144 + 12)) = 2 rows.
    fireResize(350);

    const flow = getFlowContainer(container);
    expect(flow.style.gridAutoFlow).toBe('column');
    expect(flow.style.gridTemplateRows).toBe('repeat(2, minmax(0, 144px))');

    // All 12 favorites render as compact cards (would be clipped in the old
    // vertical list). CardRoot is a div with role="article", not an <article>.
    expect(flow.querySelectorAll('[role="article"]')).toHaveLength(12);
  });
});

describe('WorkflowStatusWidget — scrollable table (replaces the flow grid)', () => {
  it('renders a table with a row per execution in its own vertical scroller', async () => {
    const rows = Array.from({ length: 10 }, (_, i) => ({
      executionId: `exec-${i}`,
      pipelineId: `pipe-${i}`,
      pipelineName: `pipeline ${i}`,
      status: i % 2 === 0 ? 'succeeded' : 'failed',
      startTime: `2026-07-1${i}T10:00:00Z`,
      durationSeconds: 60 + i,
      tenantId: 't1',
      createdAt: `2026-07-1${i}T10:00:00Z`,
      updatedAt: `2026-07-1${i}T10:01:00Z`,
    }));

    mockUseExecutionsInfinite.mockReturnValue({
      data: {
        pages: [{ data: { items: rows, pagination: { nextCursor: null, hasMore: false } } }],
      },
      dataUpdatedAt: 1,
      isLoading: false,
      isFetchingNextPage: false,
      hasNextPage: false,
      isError: false,
      fetchNextPage: vi.fn(),
      refetch: vi.fn(),
    });

    const { container } = render(<WorkflowStatusWidget widgetId="w-ws-1" />, {
      wrapper: createWrapper(),
    });

    // Every execution is a table row, not a card in a horizontal column flow.
    expect(await screen.findAllByTestId('status-pill')).toHaveLength(10);
    expect(container.querySelector('[role="grid"]')).not.toBeNull();

    // The widget shell is overflow-y-hidden, so the table brings its own
    // vertical scroller — and it no longer uses the horizontal-flow grid.
    expect(container.querySelector('.widget-scrollbar-visible')).toBeNull();
    expect(container.querySelector('.overflow-y-auto')).not.toBeNull();
  });

  it('shows the asset name once it loads, not the raw id it showed first', async () => {
    const row = {
      executionId: 'exec-n',
      pipelineId: 'pipe-n',
      pipelineName: 'Default-Image-Pipeline',
      status: 'succeeded',
      startTime: '2026-11-18T05:40:00Z',
      durationSeconds: 30,
      tenantId: 't1',
      createdAt: '2026-11-18T05:40:00Z',
      updatedAt: '2026-11-18T05:41:00Z',
      involvedAssets: ['01a1ed2bca3d_27b5e6247359'],
    };
    mockUseExecutionsInfinite.mockReturnValue({
      data: {
        pages: [{ data: { items: [row], pagination: { nextCursor: null, hasMore: false } } }],
      },
      dataUpdatedAt: 1,
      isLoading: false,
      isFetchingNextPage: false,
      hasNextPage: false,
      isError: false,
      fetchNextPage: vi.fn(),
      refetch: vi.fn(),
    });
    mockAssetNames.current = new Map();
    const { rerender } = render(<WorkflowStatusWidget widgetId="w-ws-2" />, {
      wrapper: createWrapper(),
    });
    expect(await screen.findByText('01a1ed2bca3d_27b5e6247359')).toBeTruthy();

    mockAssetNames.current = new Map([
      ['01a1ed2bca3d_27b5e6247359', { displayName: 'harbour.png' }],
    ]);
    rerender(<WorkflowStatusWidget widgetId="w-ws-2" />);
    expect(await screen.findByText('harbour.png')).toBeTruthy();
    expect(screen.queryByText('01a1ed2bca3d_27b5e6247359')).toBeNull();
    mockAssetNames.current = new Map();
  });
});
