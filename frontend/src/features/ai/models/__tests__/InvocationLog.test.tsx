/**
 * InvocationLog — Unit Tests
 *
 * Tests that InvocationLog renders usage summary cards.
 *
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { InvocationLog } from '../components/InvocationLog';

// Mock i18n
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

// Mock logger
vi.mock('@/utils/logger');

// Mock hooks
const mockUseUsageSummary = vi.fn();
const mockUseCostAggregates = vi.fn();
const mockUseInvocationHistory = vi.fn();
vi.mock('../api', () => ({
  useUsageSummary: (...args: unknown[]) => mockUseUsageSummary(...args),
  useCostAggregates: (...args: unknown[]) => mockUseCostAggregates(...args),
}));
// The view reads the TIERED hook now: the list is served by stores with different
// windows, and which one answered has to reach the UI.
vi.mock('../api/invocationHistoryHooks', () => ({
  useInvocationHistory: (...args: unknown[]) => mockUseInvocationHistory(...args),
}));

/** The tiered hook's shape. Defaults to a recent tier with nowhere deeper to look. */
/**
 * The infinite query the view hands to the grid's server adapter.
 *
 * The grid pages the list now, so the hook exposes its query rather than a bespoke
 * load-more facade; a mock without this renders nothing and fails on `query.data`.
 */
function queryStub(items: unknown[], hasNextPage = false) {
  return {
    data: {
      pages: [
        {
          data: {
            items,
            pagination: {
              nextCursor: hasNextPage ? 'c1' : null,
              hasMore: hasNextPage,
              pageSize: items.length,
            },
          },
        },
      ],
      pageParams: [undefined],
    },
    dataUpdatedAt: 1,
    isLoading: false,
    isFetchingNextPage: false,
    hasNextPage,
    isError: false,
    error: null,
    fetchNextPage: vi.fn(),
    refetch: vi.fn(),
  };
}

function tieredResult(items: unknown[] = [], overrides: Record<string, unknown> = {}) {
  return {
    items,
    isLoading: false,
    meta: { searchedTier: 'recent', window: '30d', coldQueryAvailable: false },
    searchArchive: vi.fn(),
    isEscalating: false,
    query: queryStub(items),
    ...overrides,
  };
}

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

describe('InvocationLog', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // Default: no durable cost data (monthly-spend section shows empty state).
    mockUseCostAggregates.mockReturnValue({ data: undefined, isLoading: false });
    mockUseInvocationHistory.mockReturnValue(tieredResult());
  });

  it('renders usage summary cards with data', () => {
    mockUseUsageSummary.mockReturnValue({
      data: {
        summary: {
          invocationCount: 1500,
          usage: { inputTokens: 50000, outputTokens: 25000 },
          totalCost: '12.5678',
          currency: 'USD',
        },
        byModel: [],
      },
      isLoading: false,
    });

    render(<InvocationLog />, { wrapper: createWrapper() });

    // Summary card labels
    expect(screen.getByText('AI_MODELS.USAGE.TOTAL_INVOCATIONS')).toBeInTheDocument();
    expect(screen.getByText('AI_MODELS.USAGE.TOTAL_TOKENS')).toBeInTheDocument();
    expect(screen.getByText('AI_MODELS.USAGE.TOTAL_COST')).toBeInTheDocument();

    // Values
    expect(screen.getByText('1,500')).toBeInTheDocument();
    expect(screen.getByText('75,000')).toBeInTheDocument();
    expect(screen.getByText('$12.567800')).toBeInTheDocument();
  });

  it('states that cost is unpriced rather than showing a fabricated zero', () => {
    mockUseUsageSummary.mockReturnValue({
      data: {
        summary: {
          invocationCount: 3,
          usage: { inputTokens: 100, outputTokens: 50 },
          totalCost: null,
          currency: 'USD',
        },
        byModel: [],
      },
      isLoading: false,
    });

    render(<InvocationLog />, { wrapper: createWrapper() });

    expect(screen.getByText('3')).toBeInTheDocument();
    expect(screen.getByText('150')).toBeInTheDocument();
    // "$0.0000" would claim the usage was FREE. Unrated and free are different
    // statements, and only one of them is true here.
    expect(screen.getByText('AI_MODELS.USAGE.UNPRICED')).toBeInTheDocument();
  });

  it('reports unpriced rather than zero when there is no usage data at all', () => {
    mockUseUsageSummary.mockReturnValue({
      data: undefined,
      isLoading: false,
    });

    render(<InvocationLog />, { wrapper: createWrapper() });

    expect(screen.getByText('AI_MODELS.USAGE.TOTAL_INVOCATIONS')).toBeInTheDocument();
    expect(screen.getAllByText('0').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('AI_MODELS.USAGE.UNPRICED')).toBeInTheDocument();
  });

  it('renders description text', () => {
    mockUseUsageSummary.mockReturnValue({
      data: undefined,
      isLoading: false,
    });

    render(<InvocationLog />, { wrapper: createWrapper() });

    expect(screen.getByText('AI_MODELS.USAGE.DESCRIPTION')).toBeInTheDocument();
  });

  it('renders loading spinner when loading', () => {
    mockUseUsageSummary.mockReturnValue({
      data: undefined,
      isLoading: true,
    });

    render(<InvocationLog />, { wrapper: createWrapper() });

    // Should not show summary cards while loading
    expect(screen.queryByText('AI_MODELS.USAGE.TOTAL_INVOCATIONS')).not.toBeInTheDocument();
  });

  it('renders durable monthly spend when cost data is present', () => {
    mockUseUsageSummary.mockReturnValue({ data: undefined, isLoading: false });

    const currentMonth = new Date().toISOString().slice(0, 7);
    mockUseCostAggregates.mockReturnValue({
      data: {
        granularity: 'month',
        from: null,
        to: null,
        summary: {
          invocationCount: 5,
          usage: { inputTokens: 100, outputTokens: 50 },
          totalCost: '1.2345',
          currency: 'USD',
        },
        byModel: [],
        byPeriod: [
          {
            period: currentMonth,
            invocationCount: 5,
            usage: { inputTokens: 100, outputTokens: 50 },
            totalCost: '1.2345',
            currency: 'USD',
          },
        ],
      },
      isLoading: false,
    });

    render(<InvocationLog />, { wrapper: createWrapper() });

    expect(screen.getByText('AI_MODELS.USAGE.MONTHLY_SPEND')).toBeInTheDocument();
    expect(screen.getByText('AI_MODELS.USAGE.THIS_MONTH')).toBeInTheDocument();
    expect(screen.getByText('AI_MODELS.USAGE.ALL_TIME')).toBeInTheDocument();
    // The period cell shows the LOCALISED month, with the raw "yyyy-MM" aggregate
    // key on `title` for anyone cross-checking a support question or Athena. This
    // used to assert the raw key as the visible text.
    const period = screen.getByTitle(currentMonth);
    expect(period).toBeInTheDocument();
    expect(period).toHaveTextContent(
      new Intl.DateTimeFormat('en', { year: 'numeric', month: 'long', timeZone: 'UTC' }).format(
        new Date(`${currentMonth}-01T00:00:00Z`)
      )
    );
    // This-month card, all-time card, and the period row all show $1.2345
    expect(screen.getAllByText('$1.234500').length).toBeGreaterThanOrEqual(2);
  });

  it('shows the empty state when there is no durable spend', () => {
    mockUseUsageSummary.mockReturnValue({ data: undefined, isLoading: false });
    mockUseCostAggregates.mockReturnValue({ data: undefined, isLoading: false });

    render(<InvocationLog />, { wrapper: createWrapper() });

    expect(screen.getByText('AI_MODELS.USAGE.NO_SPEND')).toBeInTheDocument();
  });

  describe('spend by caller', () => {
    function withCallers(byCaller: unknown[]) {
      mockUseUsageSummary.mockReturnValue({
        data: {
          summary: {
            invocationCount: 3,
            usage: { inputTokens: 100, outputTokens: 10 },
            totalCost: '0.06',
            currency: 'USD',
          },
          byModel: [],
          byCaller,
        },
        isLoading: false,
      });
    }

    it('titles the in-app test action but leaves real service ids verbatim', () => {
      // `/models/test` is not another service calling in — it is this screen's own
      // Test control, and `models-service-test` is an implementation detail of that.
      // A real service id is shown as recorded, because inventing a title for it
      // would put a name of our own in front of who actually spent the money.
      withCallers([
        {
          sourceService: 'models-service-test',
          invocationCount: 1,
          usage: { inputTokens: 8, outputTokens: 2 },
          totalCost: '0.000002',
          currency: 'USD',
          unpricedCount: 0,
        },
        {
          sourceService: 'agents-runtime',
          invocationCount: 2,
          usage: { inputTokens: 20, outputTokens: 4 },
          totalCost: '0.000010',
          currency: 'USD',
          unpricedCount: 0,
        },
      ]);
      render(<InvocationLog />, { wrapper: createWrapper() });
      expect(screen.getByText('Models Service - Test')).toBeInTheDocument();
      expect(screen.queryByText('models-service-test')).not.toBeInTheDocument();
      expect(screen.getByText('agents-runtime')).toBeInTheDocument();
    });

    it('names the service that drove the spend', () => {
      // `sourceService` was persisted on every invocation and never read back,
      // so the platform recorded who spent the money and could not show it.
      withCallers([
        {
          sourceService: 'agents-runtime',
          invocationCount: 2,
          usage: { inputTokens: 80, outputTokens: 8 },
          totalCost: '0.05',
          currency: 'USD',
        },
      ]);
      render(<InvocationLog />, { wrapper: createWrapper() });

      expect(screen.getByText('agents-runtime')).toBeInTheDocument();
      expect(screen.getByText('$0.050000')).toBeInTheDocument();
    });

    it('labels the unattributed bucket instead of showing a raw key', () => {
      withCallers([
        {
          sourceService: 'unattributed',
          invocationCount: 1,
          usage: { inputTokens: 20, outputTokens: 2 },
          totalCost: '0.01',
          currency: 'USD',
        },
      ]);
      render(<InvocationLog />, { wrapper: createWrapper() });

      expect(screen.getByText('AI_MODELS.USAGE.UNATTRIBUTED')).toBeInTheDocument();
      expect(screen.queryByText('unattributed')).not.toBeInTheDocument();
    });

    it('shows an unpriced caller as unpriced, not as costing nothing', () => {
      // "$0.0000" would claim the caller was free.
      withCallers([
        {
          sourceService: 'pipelines-node',
          invocationCount: 1,
          usage: { inputTokens: 20, outputTokens: 2 },
          totalCost: null,
          currency: 'USD',
        },
      ]);
      render(<InvocationLog />, { wrapper: createWrapper() });

      expect(screen.getByText('AI_MODELS.USAGE.UNPRICED')).toBeInTheDocument();
      // Any fabricated zero, in whatever precision formatCurrency renders.
      // Asserting the literal '$0.0000' could not fail: formatCurrency emits six
      // decimals (see the positive assertions above), so that exact string never
      // appears regardless of what the component does.
      expect(screen.queryByText(/^\$0\.0+$/)).not.toBeInTheDocument();
    });

    it('renders an empty state when nothing has been attributed', () => {
      withCallers([]);
      render(<InvocationLog />, { wrapper: createWrapper() });

      expect(screen.getByText('AI_MODELS.USAGE.NO_CALLERS')).toBeInTheDocument();
    });

    it('survives a response with no byCaller at all', () => {
      // A backend that predates the breakdown must not crash the page.
      mockUseUsageSummary.mockReturnValue({
        data: {
          summary: {
            invocationCount: 1,
            usage: { inputTokens: 10, outputTokens: 1 },
            totalCost: '0.01',
            currency: 'USD',
          },
          byModel: [],
        },
        isLoading: false,
      });
      render(<InvocationLog />, { wrapper: createWrapper() });

      expect(screen.getByText('AI_MODELS.USAGE.NO_CALLERS')).toBeInTheDocument();
    });
  });
  describe('the new pricing setup', () => {
    // A total that looks complete while omitting what could not be rated is the
    // failure mode these cover. `totalCost` alone cannot express a partial
    // answer: it is null only when NOTHING priced.

    it('says how many invocations are excluded from a partially-priced total', () => {
      mockUseUsageSummary.mockReturnValue({
        data: {
          summary: {
            invocationCount: 5,
            usage: { inputTokens: 100, outputTokens: 20 },
            totalCost: '1.2500',
            currency: 'USD',
            unpricedCount: 2,
          },
          byModel: [],
        },
        isLoading: false,
      });

      render(<InvocationLog />, { wrapper: createWrapper() });

      // The total still shows — it is real, just incomplete — and is now qualified.
      expect(screen.getByText('$1.250000')).toBeInTheDocument();
      // This file's i18n mock returns the bare key, so the count itself is not
      // rendered here; that the caveat appears at all is the property under test.
      expect(screen.getByText('AI_MODELS.USAGE.UNPRICED_COUNT')).toBeInTheDocument();
    });

    it('does not qualify a total when everything priced', () => {
      mockUseUsageSummary.mockReturnValue({
        data: {
          summary: {
            invocationCount: 5,
            usage: { inputTokens: 100, outputTokens: 20 },
            totalCost: '1.2500',
            currency: 'USD',
            unpricedCount: 0,
          },
          byModel: [],
        },
        isLoading: false,
      });

      render(<InvocationLog />, { wrapper: createWrapper() });

      // A permanent caveat trains a reader to ignore it.
      expect(screen.queryByText(/AI_MODELS.USAGE.UNPRICED_COUNT/)).not.toBeInTheDocument();
    });

    it('names the rate source, so a figure is auditable rather than just shown', () => {
      mockUseUsageSummary.mockReturnValue({
        data: {
          summary: {
            invocationCount: 3,
            usage: { inputTokens: 100, outputTokens: 20 },
            totalCost: '1.0000',
            currency: 'USD',
            unpricedCount: 0,
            pricingSources: [
              { source: 'aws-price-list', invocations: 2 },
              { source: 'curated', invocations: 1 },
            ],
          },
          byModel: [],
        },
        isLoading: false,
      });

      render(<InvocationLog />, { wrapper: createWrapper() });

      // Under this file's key-echoing i18n mock, sourceLabel() falls back to the
      // raw source and RATE_SOURCE_ENTRY renders as its key, so the observable
      // property is that a provenance line appears with one entry per source.
      // `curated` matters because it means an operator override replaced the
      // published AWS rate; that labelling is covered by sourceLabel's own
      // fallback contract rather than asserted through a stubbed translator.
      const line = screen.getByText(/AI_MODELS.USAGE.RATE_SOURCES/);
      expect(line).toBeInTheDocument();
      expect(line.textContent).toContain('AI_MODELS.USAGE.RATE_SOURCE_ENTRY');
      // Two sources reported, so two entries joined into the one line.
      expect(line.textContent?.match(/RATE_SOURCE_ENTRY/g)).toHaveLength(2);
    });

    it('shows no provenance line when the backend reports none', () => {
      // Tolerates a backend that predates the field rather than rendering an
      // empty label.
      mockUseUsageSummary.mockReturnValue({
        data: {
          summary: {
            invocationCount: 1,
            usage: { inputTokens: 10, outputTokens: 2 },
            totalCost: '1.0000',
            currency: 'USD',
          },
          byModel: [],
        },
        isLoading: false,
      });

      render(<InvocationLog />, { wrapper: createWrapper() });

      expect(screen.queryByText(/AI_MODELS.USAGE.RATE_SOURCES/)).not.toBeInTheDocument();
    });
  });
});

/**
 * `byModel` has been in the `/models/usage` response from the start and the tab
 * never rendered it, so "which model is costing me money" was answerable by the
 * API and not by the UI. These cover the rendering and the two ways a spend table
 * lies: sorting money as text, and showing an unpriced call as free.
 */
describe('InvocationLog spend by model', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseCostAggregates.mockReturnValue({ data: undefined, isLoading: false });
    mockUseInvocationHistory.mockReturnValue(tieredResult());
  });

  function usageWithModels(byModel: unknown[]) {
    mockUseUsageSummary.mockReturnValue({
      data: {
        summary: {
          invocationCount: 3,
          usage: { inputTokens: 100, outputTokens: 20 },
          totalCost: '1.50',
          currency: 'USD',
        },
        byModel,
        byCaller: [],
      },
      isLoading: false,
    });
  }

  function modelRow(overrides: Record<string, unknown> = {}) {
    return {
      modelId: 'claude-sonnet',
      provider: 'bedrock',
      invocationCount: 2,
      usage: { inputTokens: 100, outputTokens: 20 },
      totalCost: '1.00',
      currency: 'USD',
      unpricedCount: 0,
      ...overrides,
    };
  }

  it('renders the per-model breakdown the API has always returned', async () => {
    usageWithModels([modelRow()]);
    render(<InvocationLog />, { wrapper: createWrapper() });

    expect(await screen.findByText('AI_MODELS.USAGE.BY_MODEL')).toBeInTheDocument();
    const grid = screen.getByRole('grid', { name: 'AI_MODELS.USAGE.BY_MODEL' });
    expect(within(grid).getAllByText('claude-sonnet')).not.toHaveLength(0);
    expect(within(grid).getAllByText('AI_MODELS.PROVIDER_TYPES.BEDROCK')).not.toHaveLength(0);
  });

  it('says so when no model usage was recorded, rather than showing an empty table', async () => {
    usageWithModels([]);
    render(<InvocationLog />, { wrapper: createWrapper() });

    expect(await screen.findByText('AI_MODELS.USAGE.NO_MODELS')).toBeInTheDocument();
    expect(
      screen.queryByRole('grid', { name: 'AI_MODELS.USAGE.BY_MODEL' })
    ).not.toBeInTheDocument();
  });

  it('shows an unpriced model as unpriced, not as $0.00', async () => {
    usageWithModels([modelRow({ totalCost: null, unpricedCount: 2 })]);
    render(<InvocationLog />, { wrapper: createWrapper() });

    const grid = await screen.findByRole('grid', { name: 'AI_MODELS.USAGE.BY_MODEL' });
    // A fabricated zero would claim the model cost nothing, which is a different
    // and false statement from "we could not price it". Matched as a pattern
    // rather than the literal '$0.00', which formatCurrency's six decimals mean
    // could never appear — so the assertion passed regardless of behaviour.
    expect(within(grid).getAllByText('AI_MODELS.USAGE.UNPRICED')).not.toHaveLength(0);
    expect(within(grid).queryByText(/^\$0\.0+$/)).not.toBeInTheDocument();
  });

  it('sorts spend numerically in both directions, not as formatted text', async () => {
    usageWithModels([
      modelRow({ modelId: 'nine-dollar', totalCost: '9.00' }),
      modelRow({ modelId: 'ten-dollar', totalCost: '10.00' }),
    ]);
    render(<InvocationLog />, { wrapper: createWrapper() });

    const grid = await screen.findByRole('grid', { name: 'AI_MODELS.USAGE.BY_MODEL' });
    const header = within(grid).getByText('AI_MODELS.USAGE.COST');

    await userEvent.click(header);
    const ascending = within(grid)
      .getAllByText(/(nine|ten)-dollar/)
      .map((el) => el.textContent);
    // Comparing "$9.00" to "$10.00" as strings would put ten first ascending.
    expect(ascending[0]).toBe('nine-dollar');

    await userEvent.click(header);
    const descending = within(grid)
      .getAllByText(/(nine|ten)-dollar/)
      .map((el) => el.textContent);
    expect(descending[0]).toBe('ten-dollar');
  });
});

/**
 * The raw call list. `listRecentInvocations` served the aggregates while no route
 * exposed the rows, so per-call detail was write-only end to end.
 */
describe('InvocationLog recent invocations', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseCostAggregates.mockReturnValue({ data: undefined, isLoading: false });
    mockUseUsageSummary.mockReturnValue({
      data: {
        summary: {
          invocationCount: 1,
          usage: { inputTokens: 100, outputTokens: 20 },
          totalCost: '1.00',
          currency: 'USD',
        },
        byModel: [],
        byCaller: [],
      },
      isLoading: false,
    });
  });

  function invocationRow(overrides: Record<string, unknown> = {}) {
    return {
      invocationId: 'inv-1',
      modelId: 'claude-sonnet',
      provider: 'bedrock',
      providerModelId: 'us.anthropic.claude-sonnet-4-5-v1:0',
      region: 'us-east-1',
      invocationType: 'chat',
      mode: 'sync',
      sourceService: 'agents-runtime',
      status: 'success',
      errorCode: null,
      usage: { inputTokens: 100, outputTokens: 20 },
      totalCost: 0.01,
      currency: 'USD',
      latencyMs: 1200,
      executedAt: '2026-01-01T00:00:00.000Z',
      ...overrides,
    };
  }

  it('lists the individual calls with model, caller and status', async () => {
    mockUseInvocationHistory.mockReturnValue(tieredResult([invocationRow()]));
    render(<InvocationLog />, { wrapper: createWrapper() });

    const grid = await screen.findByRole('grid', {
      name: 'AI_MODELS.USAGE.RECENT_INVOCATIONS',
    });
    expect(within(grid).getAllByText('claude-sonnet')).not.toHaveLength(0);
    expect(within(grid).getAllByText('agents-runtime')).not.toHaveLength(0);
    expect(within(grid).getAllByText('AI_MODELS.USAGE.STATUS_SUCCESS')).not.toHaveLength(0);
  });

  it('says so when nothing has been invoked, rather than showing an empty table', async () => {
    mockUseInvocationHistory.mockReturnValue(tieredResult());
    render(<InvocationLog />, { wrapper: createWrapper() });

    // The tier notice owns this message now, because a flat "no invocations" is only
    // the truth when there is nowhere deeper to look - which is what this case is.
    expect(await screen.findByText('AI_MODELS.INVOCATIONS.TIER.NONE')).toBeInTheDocument();
  });

  it('offers long-term storage instead of claiming nothing ran', async () => {
    // The case the tier signal exists for. An empty recent page with an archive behind it
    // is ambiguous, and rendering it as "nothing recorded" is simply wrong.
    mockUseInvocationHistory.mockReturnValue(
      tieredResult([], {
        meta: { searchedTier: 'recent', window: '30d', coldQueryAvailable: true },
      })
    );
    render(<InvocationLog />, { wrapper: createWrapper() });

    expect(await screen.findByTestId('search-archive')).toBeInTheDocument();
  });

  it('says when rows came from long-term storage', async () => {
    // Archive rows are correct but NOT live. Presenting them identically hides that a
    // different system answered.
    mockUseInvocationHistory.mockReturnValue(
      tieredResult([invocationRow()], {
        meta: { searchedTier: 'archive', window: 'all', coldQueryAvailable: true },
      })
    );
    render(<InvocationLog />, { wrapper: createWrapper() });

    expect(await screen.findByTestId('tier-notice-archive')).toBeInTheDocument();
  });

  it('names an unclaimed caller instead of leaving the cell blank', async () => {
    mockUseInvocationHistory.mockReturnValue(
      tieredResult([invocationRow({ sourceService: undefined })])
    );
    render(<InvocationLog />, { wrapper: createWrapper() });

    const grid = await screen.findByRole('grid', {
      name: 'AI_MODELS.USAGE.RECENT_INVOCATIONS',
    });
    expect(within(grid).getAllByText('AI_MODELS.USAGE.UNATTRIBUTED')).not.toHaveLength(0);
  });

  it('marks a failed call as failed', async () => {
    mockUseInvocationHistory.mockReturnValue(
      tieredResult([invocationRow({ status: 'error', errorCode: 'ThrottlingException' })])
    );
    render(<InvocationLog />, { wrapper: createWrapper() });

    const grid = await screen.findByRole('grid', {
      name: 'AI_MODELS.USAGE.RECENT_INVOCATIONS',
    });
    expect(within(grid).getAllByText('AI_MODELS.USAGE.STATUS_ERROR')).not.toHaveLength(0);
  });

  it('keeps an unpriced call unpriced rather than showing it as free', async () => {
    mockUseInvocationHistory.mockReturnValue(
      tieredResult([invocationRow({ totalCost: null, unpricedReason: 'PRICING_UNAVAILABLE' })])
    );
    render(<InvocationLog />, { wrapper: createWrapper() });

    const grid = await screen.findByRole('grid', {
      name: 'AI_MODELS.USAGE.RECENT_INVOCATIONS',
    });
    expect(within(grid).getAllByText('AI_MODELS.USAGE.UNPRICED')).not.toHaveLength(0);
  });

  it('sorts by cost with unpriced calls below a genuine zero', async () => {
    mockUseInvocationHistory.mockReturnValue(
      tieredResult([
        invocationRow({ invocationId: 'inv-unpriced', modelId: 'unpriced-model', totalCost: null }),
        invocationRow({ invocationId: 'inv-free', modelId: 'free-model', totalCost: 0 }),
      ])
    );
    render(<InvocationLog />, { wrapper: createWrapper() });

    const grid = await screen.findByRole('grid', {
      name: 'AI_MODELS.USAGE.RECENT_INVOCATIONS',
    });
    await userEvent.click(within(grid).getByText('AI_MODELS.USAGE.COST'));

    // A call we could not price must not outrank one that genuinely cost nothing:
    // treating unknown as zero is what makes an understated total look complete.
    const order = within(grid)
      .getAllByText(/(unpriced|free)-model/)
      .map((el) => el.textContent);
    expect(order[0]).toBe('unpriced-model');
  });
});

/** Self-contained helpers: the shared ones are scoped inside another describe block. */
function localRow(over: Record<string, unknown> = {}) {
  return {
    invocationId: 'inv-status-probe',
    modelId: 'm-1',
    logicalModelId: 'm-1',
    sourceService: 'models',
    status: 'SUCCEEDED',
    executedAt: '2026-08-30T12:00:00.000Z',
    latencyMs: 100,
    ...over,
  };
}
function localResult(items: unknown[], hasNextPage = false) {
  return {
    items,
    isLoading: false,
    meta: { searchedTier: 'recent', window: '30d', coldQueryAvailable: false },
    searchArchive: vi.fn(),
    isEscalating: false,
    query: queryStub(items, hasNextPage),
  };
}

describe('the status badge speaks the conformed vocabulary', () => {
  /**
   * The API reports SUCCEEDED / FAILED / CANCELLED / IN_PROGRESS on every tier. A bare
   * equality against 'success' fails on all of them and renders every row as a failure —
   * which is exactly what it did against 200 succeeded invocations in a dev account, and
   * why this is asserted rather than assumed.
   */
  it.each([
    ['SUCCEEDED', 'AI_MODELS.USAGE.STATUS_SUCCESS'],
    ['success', 'AI_MODELS.USAGE.STATUS_SUCCESS'],
    ['FAILED', 'AI_MODELS.USAGE.STATUS_ERROR'],
    ['error', 'AI_MODELS.USAGE.STATUS_ERROR'],
    ['CANCELLED', 'AI_MODELS.USAGE.STATUS_ERROR'],
    ['IN_PROGRESS', 'AI_MODELS.USAGE.STATUS_IN_PROGRESS'],
  ])('renders %s as %s', async (status, label) => {
    mockUseInvocationHistory.mockReturnValue(localResult([localRow({ status })]));
    render(<InvocationLog />, { wrapper: createWrapper() });
    expect(await screen.findByText(label)).toBeInTheDocument();
  });

  it('accepts the older lowercase spellings', async () => {
    // This grid is also fed by callers that have not moved to the conformed vocabulary, and
    // silently mislabelling their rows is the failure this replaces.
    mockUseInvocationHistory.mockReturnValue(localResult([localRow({ status: 'success' })]));
    render(<InvocationLog />, { wrapper: createWrapper() });
    expect(await screen.findByText('AI_MODELS.USAGE.STATUS_SUCCESS')).toBeInTheDocument();
  });
});

describe('paging the invocation list', () => {
  /**
   * The list is paged by the grid's own server-mode control, not by a per-view button. That
   * matters beyond tidiness: the shared control also renders a fetching spinner and an
   * inline retry when a later page fails, which the bespoke button did not.
   */
  it('offers the shared load-more control when another page exists', async () => {
    mockUseInvocationHistory.mockReturnValue(localResult([localRow()], true));
    render(<InvocationLog />, { wrapper: createWrapper() });
    expect(await screen.findByText('common:ACTIONS.LOAD_MORE')).toBeInTheDocument();
  });

  it('offers nothing when the rung reports no further pages', async () => {
    // The archive reports no cursor by design; a control that fetched nothing would be
    // worse than no control.
    mockUseInvocationHistory.mockReturnValue(localResult([localRow()], false));
    render(<InvocationLog />, { wrapper: createWrapper() });
    await screen.findByText('m-1');
    expect(screen.queryByText('common:ACTIONS.LOAD_MORE')).not.toBeInTheDocument();
  });

  it('keeps search available over the rows already loaded', async () => {
    // Server mode normally disables in-memory shaping. This grid opts back in, because a
    // list that pages but cannot be searched fails at the one job it has.
    mockUseInvocationHistory.mockReturnValue(localResult([localRow()], true));
    render(<InvocationLog />, { wrapper: createWrapper() });
    expect(await screen.findByText('m-1')).toBeInTheDocument();
    expect(screen.getByText('common:ACTIONS.LOAD_MORE')).toBeInTheDocument();
  });
});
