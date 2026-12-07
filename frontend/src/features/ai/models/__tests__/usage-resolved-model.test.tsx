/**
 * The usage tables show the RESOLVED model, not only the reference.
 *
 * MODEL is the reference the caller named — an alias — and one alias can resolve
 * to several targets: re-pointed over time, or fanned out by rule_based routing.
 * Seen live in a test deployment, `background-removal` covered both a Bedrock Stability model
 * and a fal one. With only the alias on screen those read as one row, and the rate
 * that produced the cost belongs to the resolved id rather than to the alias.
 *
 * On the invocation table the resolved id existed only as a `title` tooltip, so it
 * was undiscoverable by keyboard and absent on touch.
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { InvocationLog } from '../components/InvocationLog';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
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

function createWrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

/** The live case: one alias, two resolved models, two providers. */
const REPOINTED_ALIAS = [
  {
    modelId: 'background-removal',
    aliasId: 'background-removal',
    provider: 'bedrock',
    providerModelId: 'stability.stable-image-remove-background-v1:0',
    invocationCount: 4,
    usage: { images: 4 },
    totalCost: null,
    currency: 'USD',
    unpricedCount: 4,
  },
  {
    modelId: 'background-removal',
    aliasId: 'background-removal',
    provider: 'fal',
    providerModelId: 'fal-ai/imageutils/rembg',
    invocationCount: 3,
    usage: { images: 3 },
    totalCost: null,
    currency: 'USD',
    unpricedCount: 3,
  },
];

beforeEach(() => {
  vi.clearAllMocks();
  mockUseCostAggregates.mockReturnValue({ data: undefined, isLoading: false });
  mockUseRecentInvocations.mockReturnValue({
    items: [],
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
  mockUseUsageSummary.mockReturnValue({
    data: {
      summary: { invocationCount: 7, usage: { images: 7 }, totalCost: null, currency: 'USD' },
      byModel: REPOINTED_ALIAS,
      byCaller: [],
    },
    isLoading: false,
  });
});

describe('Spend by model — resolved model column', () => {
  it('shows both resolved models for a single re-pointed alias', () => {
    render(<InvocationLog />, { wrapper: createWrapper() });

    // The alias appears twice — once per target — and each target is named.
    expect(screen.getAllByText('background-removal').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('stability.stable-image-remove-background-v1:0')).toBeInTheDocument();
    expect(screen.getByText('fal-ai/imageutils/rembg')).toBeInTheDocument();
  });

  it('renders a header for the resolved model', () => {
    render(<InvocationLog />, { wrapper: createWrapper() });
    expect(screen.getAllByText('AI_MODELS.USAGE.TH_RESOLVED_MODEL').length).toBeGreaterThan(0);
  });

  it('renders an em dash rather than "undefined" when the target is absent', () => {
    // A row written before this dimension was projected has no providerModelId.
    mockUseUsageSummary.mockReturnValue({
      data: {
        summary: { invocationCount: 1, usage: {}, totalCost: null, currency: 'USD' },
        byModel: [
          {
            modelId: 'legacy-alias',
            provider: 'bedrock',
            invocationCount: 1,
            usage: {},
            totalCost: null,
            currency: 'USD',
          },
        ],
        byCaller: [],
      },
      isLoading: false,
    });

    render(<InvocationLog />, { wrapper: createWrapper() });
    expect(screen.queryByText('undefined')).not.toBeInTheDocument();
    expect(screen.getAllByText('—').length).toBeGreaterThan(0);
  });
});

describe('Recent invocations — resolved model column', () => {
  it('shows the resolved model as text, not only as a hover tooltip', () => {
    // Rows must reach the grid through the QUERY, not `items`: the grid reads server mode
    // pages now, so a mock that only sets `items` renders an empty table.
    const rows = [
      {
        invocationId: 'inv-1',
        modelId: 'fal-audio',
        aliasId: 'fal-audio',
        provider: 'fal',
        providerModelId: 'fal-ai/ace-step',
        region: 'us-east-1',
        invocationType: 'audio_generation',
        mode: 'async',
        sourceService: 'agents-runtime',
        status: 'success',
        errorCode: null,
        usage: { audioSeconds: 5, outputs: 1 },
        totalCost: 0.001,
        currency: 'USD',
        latencyMs: 15087,
        executedAt: '2026-08-23T15:30:00.000Z',
      },
    ];
    mockUseRecentInvocations.mockReturnValue({
      items: rows,
      isLoading: false,
      meta: { searchedTier: 'recent', window: '30d', coldQueryAvailable: false },
      searchArchive: vi.fn(),
      isEscalating: false,
      query: {
        data: {
          pages: [
            {
              data: { items: rows, pagination: { nextCursor: null, hasMore: false, pageSize: 1 } },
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

    render(<InvocationLog />, { wrapper: createWrapper() });

    const resolved = screen.getByText('fal-ai/ace-step');
    expect(resolved).toBeInTheDocument();
    // Present as rendered text — a tooltip-only value is unreachable on touch.
    expect(resolved.textContent).toBe('fal-ai/ace-step');
  });
});

describe('speech token usage', () => {
  it('reports speech tokens apart from text tokens', async () => {
    const { usageParts, totalTokens } = await import('../utils/usage');
    const parts = usageParts({
      inputTokens: 200,
      outputTokens: 100,
      speechInputTokens: 1000,
      speechOutputTokens: 500,
    });
    // Folding speech into the token figure would make two turns costing 0.01 and
    // 0.0003 look identical.
    expect(parts.find((p) => p.key === 'TOKENS')?.value).toBe(300);
    expect(parts.find((p) => p.key === 'SPEECH_TOKENS')?.value).toBe(1500);
    expect(totalTokens({ speechInputTokens: 1000, inputTokens: 5 })).toBe(1005);
  });

  it('omits the speech figure when a turn has none', () => {
    // Every text invocation would otherwise carry a "0 speech" label.
    return import('../utils/usage').then(({ usageParts }) => {
      expect(usageParts({ inputTokens: 10, outputTokens: 2 }).map((p) => p.key)).toEqual([
        'TOKENS',
      ]);
    });
  });
});
