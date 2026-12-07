/**
 * CostPage / ReconciliationBanner — the ways a cost dashboard overstates itself.
 *
 * These are not rendering tests. They cover the three claims this screen could
 * make falsely: that an unverified total has been checked, that unpriced
 * consumption was free, and that a domain absent from the query spent nothing.
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { CrossDomainCostResponse, ReconciliationResponse } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));
vi.mock('@/utils/logger');

const mockUseCost = vi.fn();
const mockUseReconciliation = vi.fn();
vi.mock('../api', () => ({
  useCrossDomainCost: (...a: unknown[]) => mockUseCost(...a),
  useCostReconciliation: () => mockUseReconciliation(),
  // The banner's "Run now" affordance. Inert here: these tests are about what the
  // page RENDERS, not about triggering a reconciliation.
  useRunCostReconciliation: () => ({ mutate: vi.fn(), isPending: false }),
  costKeys: { all: ['platform', 'cost'] },
}));

import { CostPage } from '../components/CostPage';
import { ReconciliationBanner } from '../components/ReconciliationBanner';

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

function breakdown(overrides: Partial<CrossDomainCostResponse> = {}): CrossDomainCostResponse {
  return {
    groupBy: 'domain',
    from: '2026-07-14',
    to: '2026-08-13',
    currency: 'USD',
    total: '12.500000000000',
    pricedFacts: 40,
    unpricedFacts: 0,
    groups: [
      {
        label: 'ex2_dev_agents_cost',
        amount: '10.000000000000',
        pricedFacts: 30,
        unpricedFacts: 0,
      },
      {
        label: 'ex2_dev_pipelines_cost',
        amount: '2.500000000000',
        pricedFacts: 10,
        unpricedFacts: 0,
      },
    ],
    publishers: ['ex2_dev_agents_cost', 'ex2_dev_pipelines_cost'],
    ...overrides,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mockUseReconciliation.mockReturnValue({ data: undefined, isLoading: false });
  mockUseCost.mockReturnValue({
    data: breakdown(),
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
    isFetching: false,
  });
});

describe('CostPage', () => {
  it('shows the backend total, not a re-addition of the rows', async () => {
    render(<CostPage />, { wrapper: wrapper() });
    // 12.5 formatted at six places by formatCurrency.
    expect(await screen.findByText('$12.500000')).toBeInTheDocument();
  });

  it('renders a domain namespace as a readable name', async () => {
    render(<CostPage />, { wrapper: wrapper() });
    // "ex2_dev_agents_cost" is an implementation detail, not a name.
    expect(await screen.findByText('agents')).toBeInTheDocument();
    expect(screen.queryByText('ex2_dev_agents_cost')).not.toBeInTheDocument();
  });

  it('reports how many domains were included, so a zero is distinguishable', async () => {
    // A domain absent from the query and a domain that spent nothing look
    // identical in a total; the publisher count is what separates them.
    render(<CostPage />, { wrapper: wrapper() });
    expect(await screen.findByText('COST.PUBLISHERS')).toBeInTheDocument();
    expect(screen.getByText('2')).toBeInTheDocument();
  });

  it('warns when consumption could not be priced', async () => {
    mockUseCost.mockReturnValue({
      data: breakdown({ unpricedFacts: 12 }),
      isLoading: false,
      isError: false,
      error: null,
      refetch: vi.fn(),
      isFetching: false,
    });
    render(<CostPage />, { wrapper: wrapper() });
    expect(await screen.findByText('COST.UNPRICED_WARNING')).toBeInTheDocument();
  });

  it('does not warn about unpriced facts when there are none', async () => {
    render(<CostPage />, { wrapper: wrapper() });
    await screen.findByText('$12.500000');
    expect(screen.queryByText('COST.UNPRICED_WARNING')).not.toBeInTheDocument();
  });

  it('echoes the window the backend actually applied, localized', async () => {
    render(<CostPage />, { wrapper: wrapper() });
    const note = await screen.findByText(/COST.WINDOW_NOTE/);
    // Passed through formatDate, so the reader sees their locale's format rather
    // than the backend's raw ISO contract string. Which format that is depends on
    // the reader's locale, so what is asserted here is only that neither raw
    // contract date leaks; the next test pins the rendered day itself.
    expect(note.textContent).not.toContain('2026-07-14');
    expect(note.textContent).not.toContain('2026-08-13');
  });

  it('shows the same calendar day the backend was queried for', async () => {
    // Regression. ``from``/``to`` are yyyy-MM-dd UTC calendar dates, and
    // ``new Date('2026-07-14')`` is UTC midnight. Formatted without an explicit
    // zone, that instant is still 13 July for any reader behind UTC, so the label
    // read "Jul 13" for a window queried as 2026-07-14 — one day off at BOTH ends,
    // under a sentence that claimed the window was in UTC.
    //
    // The assertion compares against an explicitly-UTC rendering of the same
    // contract date rather than a hardcoded string, so it holds in every runner
    // timezone: where the two differ the local rendering fails it, and where they
    // agree there is nothing to catch.
    const asUtc = (iso: string) =>
      new Intl.DateTimeFormat(undefined, {
        year: 'numeric',
        month: 'short',
        day: 'numeric',
        timeZone: 'UTC',
      }).format(new Date(iso));

    render(<CostPage />, { wrapper: wrapper() });
    const note = await screen.findByText(/COST.WINDOW_NOTE/);

    expect(note.textContent).toContain(asUtc('2026-07-14'));
    expect(note.textContent).toContain(asUtc('2026-08-13'));
  });

  it('labels the total as this tenant, since the banner above is account-wide', async () => {
    render(<CostPage />, { wrapper: wrapper() });
    expect(await screen.findByText('COST.TOTAL_THIS_TENANT')).toBeInTheDocument();
  });

  it('surfaces the backend message on failure rather than a bare error', async () => {
    // For this endpoint the message is usually actionable — an unbounded window,
    // an unknown groupBy, or no configured publisher.
    mockUseCost.mockReturnValue({
      data: undefined,
      isLoading: false,
      isError: true,
      error: new Error("both 'from' and 'to' are required"),
      refetch: vi.fn(),
      isFetching: false,
    });
    render(<CostPage />, { wrapper: wrapper() });
    expect(await screen.findByText(/both 'from' and 'to' are required/)).toBeInTheDocument();
    expect(screen.getByText('COST.RETRY')).toBeInTheDocument();
  });

  it('requests a bounded window', async () => {
    render(<CostPage />, { wrapper: wrapper() });
    await screen.findByText('$12.500000');
    const [from, to, groupBy] = mockUseCost.mock.calls[0];
    expect(from).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    expect(to).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    expect(groupBy).toBe('domain');
  });
});

describe('ReconciliationBanner', () => {
  function banner(reconciliation?: ReconciliationResponse, isLoading = false) {
    return render(<ReconciliationBanner reconciliation={reconciliation} isLoading={isLoading} />, {
      wrapper: wrapper(),
    });
  }

  it('treats a missing verdict as unverified, never as aligned', () => {
    // The most dangerous default: an unchecked total that looks checked.
    banner(undefined);
    expect(screen.getByText('COST.RECONCILIATION.NO_DATA')).toBeInTheDocument();
    expect(screen.queryByText('COST.RECONCILIATION.ALIGNED')).not.toBeInTheDocument();
  });

  it('styles an unverified total as a warning, not a success', () => {
    const { container } = banner(undefined);
    const box = container.firstElementChild as HTMLElement;
    expect(box.className).toContain('warning');
    expect(box.className).not.toContain('success');
  });

  it('reports alignment only when the reconciler actually aligned', () => {
    banner({ status: 'aligned', lookbackHours: 48, actionable: false });
    expect(screen.getByText('COST.RECONCILIATION.ALIGNED')).toBeInTheDocument();
  });

  it('shows the signed drift percentage so the direction is readable', () => {
    // Computing MORE than the bill and computing less are different defects.
    banner({ status: 'drift', lookbackHours: 48, driftRatio: 0.42, actionable: true });
    const detail = screen.getByText(/COST.RECONCILIATION.DRIFT_DETAIL/);
    expect(detail.textContent).toContain('42');
  });

  it('distinguishes an unavailable input from a clean reconciliation', () => {
    // The reconciler ran but one side had no data, so there IS no drift figure.
    banner({ status: 'input_unavailable', lookbackHours: 48, inputUnavailable: true });
    expect(screen.getByText('COST.RECONCILIATION.INPUT_UNAVAILABLE')).toBeInTheDocument();
    expect(screen.queryByText(/DRIFT_DETAIL/)).not.toBeInTheDocument();
  });

  it('says when it was last checked', () => {
    banner({
      status: 'aligned',
      lookbackHours: 48,
      lastRunAt: new Date(Date.now() - 3600_000).toISOString(),
    });
    expect(screen.getByText(/COST.RECONCILIATION.LAST_CHECKED/)).toBeInTheDocument();
  });

  it('states which total the verdict actually covers', () => {
    // The reconciler is account-wide (an AWS bill is account-level) while the
    // breakdown below is one tenant's. Without this line the banner looks like it
    // vouches for a number it never examined — the exact false assurance this
    // component exists to prevent.
    banner({ status: 'aligned', lookbackHours: 48 });
    expect(screen.getByText('COST.RECONCILIATION.SCOPE_NOTE')).toBeInTheDocument();
  });

  it('states the scope in every state, including unverified', () => {
    for (const status of ['aligned', 'drift', 'input_unavailable', 'no_data'] as const) {
      const { unmount } = banner({ status, lookbackHours: 48, driftRatio: 0.1 });
      expect(screen.getByText('COST.RECONCILIATION.SCOPE_NOTE')).toBeInTheDocument();
      unmount();
    }
  });

  it('shows a checking state rather than an empty box while loading', () => {
    banner(undefined, true);
    expect(screen.getByText('COST.RECONCILIATION.CHECKING')).toBeInTheDocument();
  });
});

describe('the selected window is the length it claims', () => {
  /** The (from, to) the page actually asked the hook for. */
  function requestedWindow(): { from: string; to: string } {
    const calls = mockUseCost.mock.calls;
    const [from, to] = calls[calls.length - 1] as [string, string];
    return { from, to };
  }

  /** Inclusive UTC dates covered by a [from, to) pair. */
  function dayCount(from: string, to: string): number {
    const ms = Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`);
    return Math.round(ms / 86_400_000);
  }

  it('asks for exactly 30 dates by default, not 31', () => {
    // `to` is exclusive-tomorrow, so subtracting the full range produced one date
    // too many: "Last 30 days" quietly covered 31 and overstated every total.
    render(<CostPage />, { wrapper: wrapper() });
    const { from, to } = requestedWindow();
    expect(dayCount(from, to)).toBe(30);
  });

  it('narrows to exactly 7 dates when 7 days is selected', async () => {
    const user = userEvent.setup();
    render(<CostPage />, { wrapper: wrapper() });

    await user.click(screen.getByRole('button', { name: /COST.RANGE/ }));
    await user.click(screen.getByRole('option', { name: 'COST.RANGE_7D' }));

    await waitFor(() =>
      expect(dayCount(...(Object.values(requestedWindow()) as [string, string]))).toBe(7)
    );
  });

  it('ends the window today rather than yesterday', () => {
    // The end bound is exclusive, so it must be TOMORROW — a window ending today
    // exclusive would silently drop the current day's spend.
    render(<CostPage />, { wrapper: wrapper() });
    const { to } = requestedWindow();
    const tomorrow = new Date();
    tomorrow.setUTCDate(tomorrow.getUTCDate() + 1);
    expect(to).toBe(tomorrow.toISOString().slice(0, 10));
  });
});
