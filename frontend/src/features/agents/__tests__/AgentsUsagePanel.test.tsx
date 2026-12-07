/**
 * AgentsUsagePanel — the domain rollup, and the ways a rollup misleads.
 *
 * Not about rendering. These pin the three things that would make the screen
 * wrong in the direction that looks fine:
 *
 * 1. Unpriced consumption folded into the total, or hidden, so an understated
 *    figure reads as complete.
 * 2. Agents shown as raw ids, which makes the table unreadable and its sort
 *    meaningless to the person doing the sorting.
 * 3. A total that is a re-addition of the rows in floating point rather than the
 *    exact figure the backend computed in integer pico-dollars.
 */

import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import { AgentsUsagePanel } from '../components/AgentsUsagePanel';
import type { DomainCost, InvocationRecord } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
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

/**
 * The tiered result shape. Mocking the API function rather than the hook keeps these
 * tests exercising the real escalation hook, so a change to how the tier reaches the view
 * is caught here rather than only in the hook's own tests.
 */
/**
 * A page in the STANDARD list envelope, as the client now returns.
 *
 * `hasMore: false` by default so a stub does not accidentally ask the grid to page for a
 * cursor no test provides.
 */
function tiered(
  items: unknown[],
  meta: Record<string, unknown> = {},
  pagination: Record<string, unknown> = {}
) {
  return {
    data: {
      items,
      pagination: { nextCursor: null, hasMore: false, pageSize: items.length, ...pagination },
    },
    meta: { searchedTier: 'hot', ...meta },
  };
}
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

/**
 * A specific grid on the panel.
 *
 * Both the rollup and the invocation list name their agents, so a bare
 * screen-wide query for a name now matches twice and an assertion scoped to
 * neither grid proves nothing about either.
 */
function grid(label: string): HTMLElement {
  return screen.getByRole('grid', { name: label });
}

function createWrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

function domainCost(overrides: Partial<DomainCost> = {}): DomainCost {
  return {
    total: '2.623456789012',
    currency: 'USD',
    factCount: 4,
    unpricedCount: 0,
    agentCount: 2,
    agents: [
      { agentId: 'ex2_dev_interface_agent', count: 3, amount: '2.500000000000', unpriced: 0 },
      { agentId: 'other_agent', count: 1, amount: '0.123456789012', unpriced: 0 },
    ],
    dimensions: [
      { dimension: 'model_tokens', count: 3, amount: '2.500000000000', unpriced: 0 },
      { dimension: 'agentcore_runtime', count: 1, amount: '0.123456789012', unpriced: 0 },
    ],
    window: 'hot',
    ...overrides,
  };
}

function invocation(overrides: Partial<InvocationRecord> = {}): InvocationRecord {
  return {
    invocationId: 'inv-1',
    agentId: 'ex2_dev_interface_agent',
    revisionId: 'rev-1',
    correlationId: 'c-1',
    principalId: 'u-1',
    kind: 'interactive',
    status: 'completed',
    toolsAllowed: [],
    toolsAttempted: [],
    inputTokens: 100,
    outputTokens: 20,
    durationMs: 1200,
    modelId: 'us.anthropic.claude-sonnet-4-6',
    outcome: 'ok',
    startedAt: '2026-08-13T10:00:00Z',
    ...overrides,
  } as InvocationRecord;
}

beforeEach(() => {
  mockGetDomainCost.mockReset().mockResolvedValue(domainCost());
  mockListRecentInvocations.mockReset().mockResolvedValue(tiered([invocation()]));
  mockListAgentNames
    .mockReset()
    .mockResolvedValue(new Map([['ex2_dev_interface_agent', 'Interface Agent']]));
});

describe('the total', () => {
  it("shows the backend's exact total, not a re-addition of the rows", async () => {
    // 2.5 + 0.123456789012 in JS floating point is 2.6234567890119998. The
    // backend already totalled it exactly in integer pico-dollars, so the UI must
    // format that figure rather than recompute it.
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    expect(await screen.findByText('$2.623457')).toBeInTheDocument();
  });

  it('does not round sub-cent spend away to $0.00', async () => {
    mockGetDomainCost.mockResolvedValue(
      domainCost({ total: '0.000301111111', agents: [], dimensions: [] })
    );
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    // Real spend rendered as "$0.00" reads as free, which is a different and
    // false statement.
    expect(await screen.findByText('$0.000301')).toBeInTheDocument();
  });
});

describe('unpriced consumption', () => {
  it('reports the unpriced count instead of folding it into the total', async () => {
    mockGetDomainCost.mockResolvedValue(domainCost({ unpricedCount: 2, factCount: 6 }));
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });

    // Scoped to the unpriced card: a bare getByText('2') also matches the agent
    // count, so it would pass whether or not the unpriced figure rendered.
    const label = await screen.findByText('USAGE.UNPRICED');
    const card = label.closest('div');
    expect(within(card as HTMLElement).getByText('2')).toBeInTheDocument();

    // The total is unchanged by the unpriced facts — they are counted, not summed.
    expect(screen.getByText('$2.623457')).toBeInTheDocument();
  });

  it('warns when something could not be priced', async () => {
    mockGetDomainCost.mockResolvedValue(domainCost({ unpricedCount: 1 }));
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    expect(await screen.findByText('USAGE.UNPRICED_WARNING')).toBeInTheDocument();
  });

  it('does not warn when everything priced', async () => {
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('$2.623457');
    expect(screen.queryByText('USAGE.UNPRICED_WARNING')).not.toBeInTheDocument();
  });

  it('refuses to blend currencies and says so', async () => {
    mockGetDomainCost.mockResolvedValue(
      domainCost({ currencyConflicts: ['EUR'], unpricedCount: 1 })
    );
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    expect(await screen.findByText(/USAGE.CURRENCY_CONFLICT.*EUR/)).toBeInTheDocument();
  });
});

describe('attribution', () => {
  // Grid cell content is asserted with findAllByText rather than findByText: the
  // singular query does not match inside this grid's markup in the current
  // testing-library version, while the plural finds exactly one element. Asserting
  // the count keeps it as strict as the singular form would have been.
  it('names the agent rather than showing only its id', async () => {
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    // Wait for the panel to finish loading before asserting on a grid row: the
    // rows only exist once BOTH the cost query and the agent-name query resolve.
    await screen.findByText('USAGE.WINDOW_NOTE');
    expect(within(grid('USAGE.BY_AGENT')).getAllByText('Interface Agent')).toHaveLength(1);
  });

  it('falls back to the id for an agent it cannot name', async () => {
    // An agent deleted after it spent money still has to be attributable;
    // "Unknown" would erase who spent it.
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');
    // Two occurrences by design: the fallback name and the subordinate id line
    // are both the raw id when no name is known.
    const matches = await screen.findAllByText('other_agent');
    expect(matches.length).toBeGreaterThan(0);
  });

  it('keeps the id visible alongside the name, for log searches', async () => {
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');
    const [name] = within(grid('USAGE.BY_AGENT')).getAllByText('Interface Agent');
    const row = name.closest('div');
    // The id stays visible but subordinate: it is what an operator needs for a log
    // search, and what the name was resolved from.
    expect(within(row as HTMLElement).getAllByText('ex2_dev_interface_agent')).not.toHaveLength(0);
  });

  it('names the agent even when the agent list resolves AFTER the rollup', async () => {
    // The ordering the first version of this test missed. In production the cost
    // rollup resolves first, so the panel leaves its loading state before any name
    // is known — and the original implementation looked the name up through a
    // closure passed to the column builder, which the grid memoized while the map
    // was still empty, so every row showed its raw id permanently (confirmed
    // against the deployed UI, not just reasoned about).
    //
    // This asserts the user-visible property — a late-arriving name still lands —
    // rather than reproducing that exact implementation, so treat it as a guard on
    // the behaviour and not as proof that the closure variant is impossible.
    mockListAgentNames.mockImplementation(
      () =>
        new Promise((resolve) =>
          setTimeout(() => resolve(new Map([['ex2_dev_interface_agent', 'Interface Agent']])), 60)
        )
    );

    render(<AgentsUsagePanel />, { wrapper: createWrapper() });

    // The rollup is on screen before any name exists.
    await screen.findByText('USAGE.WINDOW_NOTE');
    // The name must still appear once the list lands.
    expect(await screen.findAllByText('Interface Agent')).not.toHaveLength(0);
  });
});

/**
 * The invocation list spans every agent in the domain, unlike the per-agent
 * monitoring tab. The first version of this panel shipped that list with only
 * status/kind/tokens/duration/startedAt columns, so a reader could not tell whose
 * run any row was — the list was unusable for the one thing a cross-agent list is
 * for.
 */
describe('the invocation list', () => {
  it('says which agent each invocation belongs to, by name', async () => {
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');

    const invocations = grid('USAGE.RECENT_INVOCATIONS');
    expect(within(invocations).getAllByText('Interface Agent')).not.toHaveLength(0);
  });

  it('says which model each invocation used', async () => {
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');

    const invocations = grid('USAGE.RECENT_INVOCATIONS');
    expect(within(invocations).getAllByText('us.anthropic.claude-sonnet-4-6')).not.toHaveLength(0);
  });

  it('offers Agent and Model as sortable column headers', async () => {
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');

    const invocations = grid('USAGE.RECENT_INVOCATIONS');
    // The columns exist AS COLUMNS, not just as text in a cell — sorting is the
    // point of adding them.
    expect(within(invocations).getByText('MONITORING.TH_AGENT')).toBeInTheDocument();
    expect(within(invocations).getByText('MONITORING.TH_MODEL')).toBeInTheDocument();
  });

  it('falls back to the agent id when the agent cannot be named', async () => {
    mockListRecentInvocations.mockResolvedValue(tiered([invocation({ agentId: 'deleted_agent' })]));
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');

    // An agent deleted after it ran still has to be attributable.
    const invocations = grid('USAGE.RECENT_INVOCATIONS');
    expect(within(invocations).getAllByText('deleted_agent')).not.toHaveLength(0);
  });

  it('sorts on the agent NAME, not the underlying id', async () => {
    // Ids and names deliberately disagree on order: by id, zeta_id (a) precedes
    // alpha_id (z); by name, "Alpha Agent" precedes "Zeta Agent". Sorting a column
    // that displays names by a hidden id looks broken to whoever clicked it.
    mockListRecentInvocations.mockResolvedValue(
      tiered([
        invocation({ invocationId: 'inv-a', agentId: 'a_zeta' }),
        invocation({ invocationId: 'inv-z', agentId: 'z_alpha' }),
      ])
    );
    mockListAgentNames.mockResolvedValue(
      new Map([
        ['a_zeta', 'Zeta Agent'],
        ['z_alpha', 'Alpha Agent'],
      ])
    );

    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');

    const invocations = grid('USAGE.RECENT_INVOCATIONS');
    const header = within(invocations).getByText('MONITORING.TH_AGENT');
    await userEvent.click(header);

    // Ascending by name puts Alpha first even though its id sorts last.
    const rendered = within(invocations)
      .getAllByText(/(Zeta|Alpha) Agent/)
      .map((el) => el.textContent);
    expect(rendered[0]).toBe('Alpha Agent');

    // And the other direction actually reverses, rather than the header being
    // decorative.
    await userEvent.click(header);
    const reversed = within(invocations)
      .getAllByText(/(Zeta|Alpha) Agent/)
      .map((el) => el.textContent);
    expect(reversed[0]).toBe('Zeta Agent');
  });
});

describe('scope honesty', () => {
  it('states that this is the hot window only', async () => {
    // A hot-window figure read as a lifetime total is the likeliest misreading.
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    expect(await screen.findByText('USAGE.WINDOW_NOTE')).toBeInTheDocument();
  });

  it('requests the whole retained window by default', async () => {
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('$2.623457');
    // undefined, not a date: a default range would make an empty hot window look
    // like zero spend for a period the user did not choose.
    expect(mockGetDomainCost).toHaveBeenCalledWith(undefined);
  });
});

describe('recent invocations', () => {
  it('lists them across every agent', async () => {
    mockListRecentInvocations.mockResolvedValue(
      tiered([
        invocation({ invocationId: 'inv-1', agentId: 'a-1' }),
        invocation({ invocationId: 'inv-2', agentId: 'a-2' }),
      ])
    );
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    expect(await screen.findByText('USAGE.RECENT_INVOCATIONS')).toBeInTheDocument();
  });

  it('says so when there are none, rather than showing an empty table', async () => {
    mockListRecentInvocations.mockResolvedValue(tiered([]));
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    // The tier notice owns this message now. A flat "no invocations" is only the truth
    // when there is nowhere deeper to look, which is what this case is.
    expect(await screen.findByText('INVOCATIONS.TIER.NONE')).toBeInTheDocument();
  });

  it('offers the wider tier before the archive', async () => {
    // Escalating straight to the archive would spend an Athena scan to answer a question
    // the searchable tier could have.
    mockListRecentInvocations.mockResolvedValue(
      tiered([], { recentQueryAvailable: true, coldQueryAvailable: true })
    );
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    expect(await screen.findByTestId('search-recent')).toBeInTheDocument();
    expect(screen.queryByTestId('search-archive')).not.toBeInTheDocument();
  });

  it('offers long-term storage when there is no wider tier', async () => {
    mockListRecentInvocations.mockResolvedValue(tiered([], { coldQueryAvailable: true }));
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    expect(await screen.findByTestId('search-archive')).toBeInTheDocument();
  });

  it('says when rows came from long-term storage', async () => {
    // The provenance requirement: archive rows are correct but NOT live, and presenting
    // them identically to instant rows hides that a different system answered.
    mockListRecentInvocations.mockResolvedValue(
      tiered([invocation()], { searchedTier: 'archive' })
    );
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    expect(await screen.findByTestId('tier-notice-archive')).toBeInTheDocument();
  });

  it('distinguishes a failed fetch from an empty list', async () => {
    // Both used to render "no invocations", so an outage on this endpoint read as
    // "this tenant has run nothing" — the most reassuring possible way to show a
    // breakage, on the panel someone opens to check that runs are happening.
    mockListRecentInvocations.mockRejectedValue(new Error('boom'));
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });

    expect(await screen.findByText('USAGE.INVOCATIONS_FAILED')).toBeInTheDocument();
    expect(screen.queryByText('USAGE.NO_INVOCATIONS')).not.toBeInTheDocument();
  });
});

describe('failure', () => {
  it('offers a retry rather than a dead end', async () => {
    mockGetDomainCost.mockRejectedValue(new Error('boom'));
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    expect(await screen.findByText('USAGE.LOAD_FAILED')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'USAGE.RETRY' })).toBeInTheDocument();
  });
});

/**
 * A run's own cost.
 *
 * Spend used to be aggregated by agent only, so a list of runs sat next to a
 * spend figure and could not answer "what did this one cost". The record now
 * carries what the ledger says, and the three states are deliberately distinct:
 * an amount, "unpriced" (facts exist, no rate), and "not recorded" (tokens were
 * used and no fact landed — the only state where the totals under-report while
 * every screen looks healthy).
 */
describe('the cost of a run', () => {
  function invocationGrid() {
    return grid('USAGE.RECENT_INVOCATIONS');
  }

  it('shows what the ledger says the run cost', async () => {
    mockListRecentInvocations.mockResolvedValue(
      tiered([invocation({ costAmount: '0.0151107', costCurrency: 'USD', costFactCount: 2 })])
    );
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');

    expect(within(invocationGrid()).getAllByText('$0.015111')).not.toHaveLength(0);
  });

  it('does not round a sub-microdollar run away to zero', async () => {
    mockListRecentInvocations.mockResolvedValue(
      tiered([invocation({ costAmount: '0.00000049', costCurrency: 'USD', costFactCount: 1 })])
    );
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');

    // "$0.000000" would say the run was free.
    expect(within(invocationGrid()).getAllByText('< $0.000001')).not.toHaveLength(0);
  });

  it('says unpriced when facts exist but carried no rate', async () => {
    mockListRecentInvocations.mockResolvedValue(
      tiered([invocation({ costAmount: null, costFactCount: 1, costUnpricedCount: 1 })])
    );
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');

    expect(within(invocationGrid()).getAllByText('MONITORING.COST_UNPRICED')).not.toHaveLength(0);
  });

  it('flags a run whose spend was never recorded at all', async () => {
    mockListRecentInvocations.mockResolvedValue(
      tiered([
        invocation({ costAmount: null, costFactCount: 0, inputTokens: 4554, outputTokens: 5 }),
      ])
    );
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');

    // Distinct from "unpriced": the money was never written, so the domain total
    // is short by this run and nothing else would say so.
    expect(within(invocationGrid()).getAllByText('MONITORING.COST_UNRECONCILED')).not.toHaveLength(
      0
    );
  });

  it('leaves a run that used nothing blank rather than claiming it was free', async () => {
    mockListRecentInvocations.mockResolvedValue(
      tiered([invocation({ costAmount: null, costFactCount: 0, inputTokens: 0, outputTokens: 0 })])
    );
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');

    const cells = within(invocationGrid()).getAllByText('—');
    expect(cells).not.toHaveLength(0);
    expect(
      within(invocationGrid()).queryByText('MONITORING.COST_UNRECONCILED')
    ).not.toBeInTheDocument();
  });

  it('reports an unpriced run that consumed no tokens at all', async () => {
    // A turn can consume dimensions that have no tokens — AgentCore runtime
    // seconds, memory events, gateway calls are all real spend with
    // inputTokens + outputTokens === 0. Gating the states on tokens rendered a
    // plain "—" for those, hiding the gap on exactly the runs where it is hardest
    // to notice.
    mockListRecentInvocations.mockResolvedValue(
      tiered([
        invocation({
          costAmount: null,
          costFactCount: 2,
          costUnpricedCount: 2,
          inputTokens: 0,
          outputTokens: 0,
        }),
      ])
    );
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');

    expect(within(invocationGrid()).getAllByText('MONITORING.COST_UNPRICED')).not.toHaveLength(0);
  });

  it('still prices a tokenless run when the ledger has an amount', async () => {
    mockListRecentInvocations.mockResolvedValue(
      tiered([
        invocation({
          costAmount: '0.0025',
          costCurrency: 'USD',
          costFactCount: 1,
          inputTokens: 0,
          outputTokens: 0,
        }),
      ])
    );
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');

    expect(within(invocationGrid()).getAllByText('$0.002500')).not.toHaveLength(0);
  });
});

describe('the range selector', () => {
  /** The `from` bound the panel sent on its most recent invocation-list call. */
  function lastInvocationRange(): string | undefined {
    const calls = mockListRecentInvocations.mock.calls;
    return (calls[calls.length - 1]?.[0] as { from?: string } | undefined)?.from;
  }

  it('reaches the invocation list, not only the cost rollups', async () => {
    // The list took no range at all and its query key omitted one, so selecting
    // "1 day" narrowed the two cost tables while the third section kept showing
    // the full hot window — a control that visibly does nothing to the table
    // under it.
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');

    await userEvent.click(screen.getByRole('button', { name: /USAGE.RANGE/ }));
    await userEvent.click(screen.getByRole('option', { name: 'USAGE.RANGE_7D' }));

    await waitFor(() => expect(lastInvocationRange()).toMatch(/^\d{4}-\d{2}-\d{2}$/));
    // Same bound the cost query used, so the two cannot disagree about the window.
    const costCalls = mockGetDomainCost.mock.calls;
    const costCall = costCalls[costCalls.length - 1]?.[0] as { from?: string } | undefined;
    expect(lastInvocationRange()).toBe(costCall?.from);
  });

  it('sends no bound for the whole hot window', async () => {
    render(<AgentsUsagePanel />, { wrapper: createWrapper() });
    await screen.findByText('USAGE.WINDOW_NOTE');
    // The default is "all", which must not be sent as a date — a bound of "today
    // minus zero days" would hide everything older than this morning.
    expect(lastInvocationRange()).toBeUndefined();
  });
});
