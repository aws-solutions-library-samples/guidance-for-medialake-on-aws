/**
 * AgentCostPanel — the ways a cost UI quietly lies.
 *
 * These tests are not about rendering; they are about the two mistakes that
 * would make the number on screen wrong in the direction that looks fine:
 * folding unpriced consumption into the total, and rounding sub-cent amounts to
 * "$0.00" so real spend reads as free.
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import { AgentCostPanel } from '../components/AgentCostPanel';
import type { AgentCost } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));
vi.mock('@/utils/logger');

const mockGetAgentCost = vi.fn();
vi.mock('../api/agentsApi', async () => {
  const actual = await vi.importActual<typeof import('../api/agentsApi')>('../api/agentsApi');
  return {
    ...actual,
    getAgentCost: (...args: unknown[]) => mockGetAgentCost(...args),
  };
});

function createWrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

function cost(overrides: Partial<AgentCost> = {}): AgentCost {
  return {
    agentId: 'agent_1',
    total: '0.065300000000',
    currency: 'USD',
    factCount: 3,
    unpricedCount: 0,
    dimensions: [
      { dimension: 'model_tokens', count: 2, amount: '0.065000000000', unpriced: 0 },
      { dimension: 'agentcore_runtime', count: 1, amount: '0.000300000000', unpriced: 0 },
    ],
    window: 'hot',
    ...overrides,
  };
}

describe('AgentCostPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('shows the total the backend computed, not a re-sum of the rows', async () => {
    // The backend totals in Decimal. Re-adding the rows in JS is where
    // sub-cent precision would be lost, so the total must come from the payload
    // even when the rows would appear to add up to it.
    mockGetAgentCost.mockResolvedValue(cost({ total: '0.999999000000' }));
    render(<AgentCostPanel agentId="agent_1" />, { wrapper: createWrapper() });

    expect(await screen.findByText('$0.999999')).toBeInTheDocument();
  });

  it('renders sub-cent spend at six decimals rather than rounding to zero', async () => {
    // At two decimals every real single-turn cost displays as "$0.00", which
    // reads as "free" rather than "small". Both the total card and the row show
    // the same figure here, hence findAll.
    mockGetAgentCost.mockResolvedValue(
      cost({
        total: '0.000004000000',
        dimensions: [
          { dimension: 'model_tokens', count: 1, amount: '0.000004000000', unpriced: 0 },
        ],
      })
    );
    render(<AgentCostPanel agentId="agent_1" />, { wrapper: createWrapper() });

    expect((await screen.findAllByText('$0.000004')).length).toBeGreaterThan(0);
    expect(screen.queryByText('$0.00')).not.toBeInTheDocument();
  });

  it('surfaces unpriced consumption instead of hiding or folding it in', async () => {
    mockGetAgentCost.mockResolvedValue(cost({ unpricedCount: 4 }));
    render(<AgentCostPanel agentId="agent_1" />, { wrapper: createWrapper() });

    expect(await screen.findByText('COST.UNPRICED_WARNING')).toBeInTheDocument();
    expect(screen.getByText('4')).toBeInTheDocument();
  });

  it('does not warn when everything was priced', async () => {
    mockGetAgentCost.mockResolvedValue(cost({ unpricedCount: 0 }));
    render(<AgentCostPanel agentId="agent_1" />, { wrapper: createWrapper() });

    await screen.findByText('COST.TOTAL');
    expect(screen.queryByText('COST.UNPRICED_WARNING')).not.toBeInTheDocument();
  });

  it('states that the figure is the hot window only', async () => {
    // A hot-window figure read as a lifetime total is the likeliest way this
    // screen gets misunderstood.
    mockGetAgentCost.mockResolvedValue(cost());
    render(<AgentCostPanel agentId="agent_1" />, { wrapper: createWrapper() });

    expect(await screen.findByText('COST.WINDOW_NOTE')).toBeInTheDocument();
  });

  it('falls back to the raw identifier for an unknown dimension', async () => {
    // A dimension added by the backend must show up as an unfamiliar name, not
    // vanish from the breakdown while still counting toward the total.
    mockGetAgentCost.mockResolvedValue(
      cost({
        dimensions: [
          { dimension: 'some_future_dimension', count: 1, amount: '0.001000000000', unpriced: 0 },
        ],
      })
    );
    render(<AgentCostPanel agentId="agent_1" />, { wrapper: createWrapper() });

    // Wait for the panel to finish loading before asserting on a grid row: the
    // row only exists once the query has resolved.
    await screen.findByText('COST.WINDOW_NOTE');
    expect(await screen.findByText('some_future_dimension')).toBeInTheDocument();
  });

  it('renders an empty state rather than a misleading zero total', async () => {
    mockGetAgentCost.mockResolvedValue(
      cost({ total: '0', factCount: 0, dimensions: [], unpricedCount: 0 })
    );
    render(<AgentCostPanel agentId="agent_1" />, { wrapper: createWrapper() });

    expect(await screen.findByText('COST.EMPTY')).toBeInTheDocument();
  });

  it('reports a load failure instead of showing zero spend', async () => {
    // Rendering "$0.000000" on an error would claim the agent cost nothing.
    mockGetAgentCost.mockRejectedValue(new Error('boom'));
    render(<AgentCostPanel agentId="agent_1" />, { wrapper: createWrapper() });

    expect(await screen.findByText('COST.LOAD_FAILED')).toBeInTheDocument();
  });
});
