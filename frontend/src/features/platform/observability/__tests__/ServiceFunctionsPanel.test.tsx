/**
 * ServiceFunctionsPanel — the per-Lambda breakdown on the service page.
 *
 * Pins the behaviours that make a domain with many functions usable: every function
 * renders its own card, the search filters by name, and loading/error/empty are
 * distinct states rather than one blank. The MetricPanel/chart internals are covered
 * by their own tests, so this stubs them to a marker and asserts on structure.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { ServiceFunction } from '../types';

const mockT = (key: string, opts?: Record<string, unknown>) =>
  opts && 'count' in opts ? `${key}:${opts.count}` : key;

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

// The chart is exercised elsewhere; here it only needs to prove a panel rendered.
vi.mock('../components/MetricPanel', () => ({
  MetricPanel: ({ title }: { title: string }) => <div data-testid="metric-panel">{title}</div>,
}));

import { ServiceFunctionsPanel } from '../components/ServiceFunctionsPanel';

function fn(name: string): ServiceFunction {
  return {
    function: name,
    series: [{ metric: 'invocations', label: 'Invocations', unit: 'Count', datapoints: [] }],
  };
}

const FUNCTIONS = [fn('ex2-dev-assets-api'), fn('ex2-dev-assets-worker')];

/** More functions than the panel renders at once, to exercise the bound. */
const MANY = Array.from({ length: 9 }, (_, i) => fn(`ex2-dev-assets-fn-${i}`));

describe('ServiceFunctionsPanel', () => {
  it('renders a card per function', () => {
    render(<ServiceFunctionsPanel functions={FUNCTIONS} isLoading={false} isError={false} />);
    expect(screen.getByText('ex2-dev-assets-api')).toBeInTheDocument();
    expect(screen.getByText('ex2-dev-assets-worker')).toBeInTheDocument();
  });

  it('bounds how many cards render at once and reveals the rest on request', async () => {
    // Each card draws three charts, so an unbounded list is 3x the function count in
    // simultaneous measured SVG plots. The bound is what keeps a wide domain cheap.
    const user = userEvent.setup();
    render(<ServiceFunctionsPanel functions={MANY} isLoading={false} isError={false} />);

    expect(screen.getByText('ex2-dev-assets-fn-0')).toBeInTheDocument();
    expect(screen.queryByText('ex2-dev-assets-fn-8')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /SHOW_MORE_FUNCTIONS/ }));
    expect(screen.getByText('ex2-dev-assets-fn-8')).toBeInTheDocument();
  });

  it('filters functions by name', async () => {
    const user = userEvent.setup();
    render(<ServiceFunctionsPanel functions={FUNCTIONS} isLoading={false} isError={false} />);

    await user.type(
      screen.getByLabelText('PLATFORM_OBSERVABILITY.SERVICE.FUNCTION_SEARCH'),
      'worker'
    );

    expect(screen.queryByText('ex2-dev-assets-api')).not.toBeInTheDocument();
    expect(screen.getByText('ex2-dev-assets-worker')).toBeInTheDocument();
  });

  it('shows a distinct empty state when there are no functions', () => {
    render(<ServiceFunctionsPanel functions={[]} isLoading={false} isError={false} />);
    expect(screen.getByText('PLATFORM_OBSERVABILITY.SERVICE.NO_FUNCTIONS')).toBeInTheDocument();
  });

  it('shows an error state distinct from empty', () => {
    render(<ServiceFunctionsPanel functions={[]} isLoading={false} isError />);
    expect(screen.getByText('PLATFORM_OBSERVABILITY.SERVICE.FUNCTIONS_FAILED')).toBeInTheDocument();
  });
});
