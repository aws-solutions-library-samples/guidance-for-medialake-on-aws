/**
 * InvocationLog — grid identity stability.
 *
 * WHY THIS TEST EXISTS
 * Every grid on this tab passed a freshly-built `columns` array and a
 * `?? []` fallback for `data`, so both changed identity on every render. That is
 * harmless until sorting state changes, at which point the grid re-renders, sees
 * new identities, and re-renders again — clicking any column header froze the
 * deployed tab with the renderer pegged at ~110% CPU. It was invisible in jsdom
 * (the interaction tests sorted happily) and only showed up in a real browser.
 *
 * So this asserts the INVARIANT rather than the symptom: across a re-render with
 * unchanged inputs, every grid must receive referentially identical `columns` and
 * `data`. That is checkable without a browser, and it is the property whose
 * absence caused the freeze.
 */

import { render } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

// A STABLE `t`, as react-i18next actually returns: its `t` is referentially
// stable for a given namespace and language and changes only when one of those
// changes. A mock that minted a new function per render would invalidate the
// components' `[t]` memos and report a failure that cannot happen in the app.
const stableT = (key: string) => key;
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: stableT }),
}));
vi.mock('@/utils/logger');

const mockUseUsageSummary = vi.fn();
const mockUseCostAggregates = vi.fn();
const mockUseRecentInvocations = vi.fn();
vi.mock('../api', () => ({
  useUsageSummary: (...args: unknown[]) => mockUseUsageSummary(...args),
  useCostAggregates: (...args: unknown[]) => mockUseCostAggregates(...args),
}));

// The view reads the tiered hook now. Mocked separately because it lives in its own module.
vi.mock('../api/invocationHistoryHooks', () => ({
  useInvocationHistory: (...args: unknown[]) => mockUseRecentInvocations(...args),
}));

/** Every `useDataGrid` call, in order, per render pass. */
const gridCalls: Array<{ gridId: string; columns: unknown; data: unknown }> = [];

vi.mock('@/shared/components/ui/data-grid', async () => {
  const actual = await vi.importActual<typeof import('@/shared/components/ui/data-grid')>(
    '@/shared/components/ui/data-grid'
  );
  return {
    ...actual,
    // Records the identities it was handed, then delegates so the component still
    // renders for real.
    useDataGrid: (options: Parameters<typeof actual.useDataGrid>[0]) => {
      gridCalls.push({
        gridId: options.gridId as string,
        columns: options.columns,
        data: options.data,
      });
      return actual.useDataGrid(options as never);
    },
  };
});

const { InvocationLog } = await import('../components/InvocationLog');

function createWrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

describe('InvocationLog grid identity stability', () => {
  beforeEach(() => {
    gridCalls.length = 0;

    // Stable hook results, as react-query would hand back for unchanged data.
    const usage = {
      summary: {
        invocationCount: 2,
        usage: { inputTokens: 100, outputTokens: 20 },
        totalCost: '1.00',
        currency: 'USD',
      },
      byModel: [
        {
          modelId: 'claude',
          provider: 'bedrock',
          invocationCount: 1,
          usage: { inputTokens: 10, outputTokens: 2 },
          totalCost: '1.00',
          currency: 'USD',
          unpricedCount: 0,
        },
      ],
      byCaller: [
        {
          sourceService: 'agents-runtime',
          invocationCount: 1,
          usage: { inputTokens: 10, outputTokens: 2 },
          totalCost: '1.00',
          currency: 'USD',
          unpricedCount: 0,
        },
      ],
    };
    const cost = {
      summary: { totalCost: '1.00', currency: 'USD' },
      byPeriod: [{ period: '2026-08', invocationCount: 1, totalCost: '1.00', currency: 'USD' }],
    };
    const invocations = [
      {
        invocationId: 'inv-1',
        modelId: 'claude',
        provider: 'bedrock',
        providerModelId: 'us.anthropic.claude',
        region: 'us-east-1',
        invocationType: 'chat',
        mode: 'sync' as const,
        sourceService: 'agents-runtime',
        status: 'success' as const,
        errorCode: null,
        usage: { inputTokens: 10, outputTokens: 2 },
        totalCost: 1,
        currency: 'USD',
        latencyMs: 100,
        executedAt: '2026-08-13T00:00:00.000Z',
      },
    ];

    mockUseUsageSummary.mockReturnValue({ data: usage, isLoading: false });
    mockUseCostAggregates.mockReturnValue({ data: cost, isLoading: false });
    mockUseRecentInvocations.mockReturnValue({
      items: invocations,
      isLoading: false,
      meta: { searchedTier: 'recent', window: '30d', coldQueryAvailable: false },
      searchArchive: vi.fn(),
      isEscalating: false,
      // The view hands this to the grid's server adapter, which reads `query.data.pages`.
      query: {
        data: {
          pages: [
            {
              data: {
                items: invocations ?? [],
                pagination: { nextCursor: null, hasMore: false, pageSize: 0 },
              },
            },
          ],
          pageParams: [undefined],
        },
        dataUpdatedAt: 1,
        isLoading: false,
        isFetchingNextPage: false,
        hasNextPage: false,
        isError: false,
        error: null,
        fetchNextPage: vi.fn(),
        refetch: vi.fn(),
      },
    });
  });

  it('hands every grid the same columns and data across a re-render', () => {
    const { rerender } = render(<InvocationLog />, { wrapper: createWrapper() });

    const firstPass = [...gridCalls];
    expect(firstPass.length).toBeGreaterThanOrEqual(4);

    gridCalls.length = 0;
    rerender(<InvocationLog />);

    const secondPass = [...gridCalls];
    // Same grids, same order.
    expect(secondPass.map((c) => c.gridId)).toEqual(firstPass.map((c) => c.gridId));

    for (const [index, before] of firstPass.entries()) {
      const after = secondPass[index];
      // Referential identity, not deep equality: a deep-equal but freshly
      // allocated array is exactly the bug — it is what made a sort click loop.
      expect(after.columns, `columns identity for ${before.gridId}`).toBe(before.columns);
      expect(after.data, `data identity for ${before.gridId}`).toBe(before.data);
    }
  });

  it('keeps identities stable when a breakdown is absent and defaults to empty', () => {
    // The `?? []` path was the other half of the bug: a missing breakdown minted a
    // brand-new empty array on every render.
    mockUseUsageSummary.mockReturnValue({
      data: { summary: undefined, byModel: undefined, byCaller: undefined },
      isLoading: false,
    });
    mockUseRecentInvocations.mockReturnValue({
      items: undefined,
      isLoading: false,
      meta: { searchedTier: 'recent', window: '30d', coldQueryAvailable: false },
      searchArchive: vi.fn(),
      isEscalating: false,
      // The view hands this to the grid's server adapter, which reads `query.data.pages`.
      query: {
        data: {
          pages: [
            { data: { items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 0 } } },
          ],
          pageParams: [undefined],
        },
        dataUpdatedAt: 1,
        isLoading: false,
        isFetchingNextPage: false,
        hasNextPage: false,
        isError: false,
        error: null,
        fetchNextPage: vi.fn(),
        refetch: vi.fn(),
      },
    });

    const { rerender } = render(<InvocationLog />, { wrapper: createWrapper() });
    const firstPass = [...gridCalls];
    gridCalls.length = 0;
    rerender(<InvocationLog />);

    // Same grids, in the same order. Indexing gridCalls[index] without this
    // fails with "Cannot read properties of undefined" if the second pass
    // records fewer calls — which names nothing, where this names the grid.
    expect(gridCalls.map((call) => call.gridId)).toEqual(firstPass.map((call) => call.gridId));

    for (const [index, before] of firstPass.entries()) {
      expect(gridCalls[index].data, `empty data identity for ${before.gridId}`).toBe(before.data);
      // Columns too, not just data: an unstable columns array on the
      // empty-breakdown path loops the grid exactly the same way, and the
      // first test in this file asserts both.
      expect(gridCalls[index].columns, `empty columns identity for ${before.gridId}`).toBe(
        before.columns
      );
    }
  });
});
