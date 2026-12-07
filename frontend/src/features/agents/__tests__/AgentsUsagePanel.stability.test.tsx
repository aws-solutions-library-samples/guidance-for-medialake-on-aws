/**
 * AgentsUsagePanel — grid identity stability.
 *
 * The companion to the Models tab's version of this test. Both panels built their
 * `columns` inline and defaulted `data` with `?? []`, so both changed identity on
 * every render; the moment sorting state changed the grid re-rendered, saw new
 * identities, and re-rendered again. In a real browser a single click on a column
 * header froze the tab (renderer pegged at ~110% CPU). jsdom interaction tests
 * sorted happily throughout, so only this identity invariant catches it.
 */

import { render } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

// Stable `t`, matching react-i18next (its `t` changes only with namespace or
// language). A per-render function would invalidate the panel's `[t]` memos and
// fail for a reason that cannot occur in the app.
const stableT = (key: string, opts?: Record<string, unknown>) =>
  opts ? `${key}:${JSON.stringify(opts)}` : key;
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: stableT }),
}));
vi.mock('@/utils/logger');
// Invocation rows link to their run page; no router here.
vi.mock('@tanstack/react-router', async () => {
  const actual =
    await vi.importActual<typeof import('@tanstack/react-router')>('@tanstack/react-router');
  return {
    ...actual,
    Link: ({ children }: { children: React.ReactNode }) => <a>{children}</a>,
  };
});

const mockGetDomainCost = vi.fn();
const mockListRecentInvocations = vi.fn();
const mockListAgentNames = vi.fn();
vi.mock('../api/agentsApi', async () => {
  const actual = await vi.importActual<typeof import('../api/agentsApi')>('../api/agentsApi');
  return {
    ...actual,
    getDomainCost: (...args: unknown[]) => mockGetDomainCost(...args),
    listRecentInvocationsTiered: (...args: unknown[]) => mockListRecentInvocations(...args),
    listAgentNames: (...args: unknown[]) => mockListAgentNames(...args),
  };
});

const gridCalls: Array<{ gridId: string; columns: unknown; data: unknown }> = [];

vi.mock('@/shared/components/ui/data-grid', async () => {
  const actual = await vi.importActual<typeof import('@/shared/components/ui/data-grid')>(
    '@/shared/components/ui/data-grid'
  );
  return {
    ...actual,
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

const { AgentsUsagePanel } = await import('../components/AgentsUsagePanel');

function createWrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

describe('AgentsUsagePanel grid identity stability', () => {
  beforeEach(() => {
    gridCalls.length = 0;
    mockGetDomainCost.mockReset().mockResolvedValue({
      total: '1.0',
      currency: 'USD',
      factCount: 1,
      unpricedCount: 0,
      agentCount: 1,
      agents: [{ agentId: 'a1', count: 1, amount: '1.0', unpriced: 0 }],
      dimensions: [{ dimension: 'model_tokens', count: 1, amount: '1.0', unpriced: 0 }],
      window: 'hot',
    });
    mockListRecentInvocations.mockReset().mockResolvedValue({
      data: { items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 0 } },
      meta: { searchedTier: 'hot' },
    });
    // listAgentNames, not listAgents: the panel calls the former, and the former
    // calls listAgents through the MODULE-LOCAL binding — which a namespace
    // override does not intercept. Mocking listAgents left the name lookup hitting
    // the real api.get, so this test depended on a failing request.
    mockListAgentNames.mockReset().mockResolvedValue(new Map([['a1', 'Agent One']]));
  });

  it('hands every grid the same columns and data across a re-render', async () => {
    const { rerender, findByText } = render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    // Wait for the panel to leave its loading state so all three grids have been
    // constructed before identities are compared.
    await findByText('USAGE.WINDOW_NOTE');

    gridCalls.length = 0;
    rerender(<AgentsUsagePanel />);
    const firstPass = [...gridCalls];
    expect(firstPass.length).toBeGreaterThanOrEqual(3);

    gridCalls.length = 0;
    rerender(<AgentsUsagePanel />);
    const secondPass = [...gridCalls];

    expect(secondPass.map((c) => c.gridId)).toEqual(firstPass.map((c) => c.gridId));
    for (const [index, before] of firstPass.entries()) {
      // Referential identity: a deep-equal but freshly allocated array is the bug.
      expect(secondPass[index].columns, `columns identity for ${before.gridId}`).toBe(
        before.columns
      );
      expect(secondPass[index].data, `data identity for ${before.gridId}`).toBe(before.data);
    }
  });
});
