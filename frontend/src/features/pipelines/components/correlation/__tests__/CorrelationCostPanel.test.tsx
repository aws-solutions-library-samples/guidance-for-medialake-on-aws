/**
 * CorrelationCostPanel — the qualifications, not the layout.
 *
 * - nothing metered anywhere never renders as $0.00;
 * - a lower bound is labelled MINIMUM, and a missing run is named as a gap;
 * - the two authorities are shown separately;
 * - coverage `pending` / `ledger_gap` each produce their own note;
 * - the price book basis is always on screen.
 */

import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));

const { useCorrelationCostMock } = vi.hoisted(() => ({ useCorrelationCostMock: vi.fn() }));
vi.mock('../../../api/correlations', () => ({
  useCorrelationCost: useCorrelationCostMock,
}));

import { CorrelationCostPanel } from '../CorrelationCostPanel';
import type { CorrelationCost } from '../../../api/correlations';

function response(overrides: Partial<CorrelationCost> = {}): CorrelationCost {
  return {
    correlationId: 'corr-1',
    priceBookVersion: '2026-08-31',
    priceBookRegion: 'us-east-1',
    currency: 'USD',
    asOf: '2026-09-01T00:00:00Z',
    totalCostUsd: 2.5,
    stepCostUsd: 2.0,
    modelCostUsd: 0.5,
    meteredAny: true,
    complete: true,
    amountIsLowerBound: false,
    unpricedServices: [],
    modelInvocationCount: 3,
    modelUnpricedCount: 0,
    modelCoverage: 'complete',
    executionCount: 2,
    missingExecutionCount: 0,
    missingExecutionIds: [],
    truncated: false,
    final: true,
    executions: [
      {
        executionId: 'e1',
        pipelineId: 'p1',
        pipelineName: 'Producer',
        status: 'succeeded',
        totalCostUsd: 2.0,
        stepCostUsd: 2.0,
        modelCostUsd: null,
        metered: true,
        complete: true,
        modelInvocationCount: 0,
        modelUnpricedCount: 0,
      },
      {
        executionId: 'e2',
        pipelineId: 'p2',
        pipelineName: 'Consumer',
        status: 'succeeded',
        totalCostUsd: 0.5,
        stepCostUsd: null,
        modelCostUsd: 0.5,
        metered: true,
        complete: true,
        modelInvocationCount: 3,
        modelUnpricedCount: 0,
      },
    ],
    ...overrides,
  };
}

function state(overrides: Record<string, unknown> = {}) {
  return { data: response(), isLoading: false, error: null, ...overrides };
}

describe('CorrelationCostPanel', () => {
  beforeEach(() => {
    useCorrelationCostMock.mockReset();
    useCorrelationCostMock.mockReturnValue(state());
  });

  it('shows the total and the two authorities separately', () => {
    render(<CorrelationCostPanel correlationId="corr-1" />);
    expect(screen.getByTestId('correlation-cost-total')).toHaveTextContent('$2.50');
    expect(screen.getByTestId('correlation-cost-split')).toHaveTextContent('$2.00');
    expect(screen.getByTestId('correlation-cost-split')).toHaveTextContent('$0.50');
    expect(screen.queryByTestId('correlation-cost-partial')).not.toBeInTheDocument();
    expect(screen.queryByTestId('correlation-cost-not-final')).not.toBeInTheDocument();
  });

  it('always shows the price book basis', () => {
    render(<CorrelationCostPanel correlationId="corr-1" />);
    expect(screen.getByTestId('correlation-cost-basis')).toHaveTextContent('2026-08-31');
  });

  it('reports nothing metered instead of $0.00', () => {
    useCorrelationCostMock.mockReturnValue(
      state({ data: response({ meteredAny: false, totalCostUsd: null }) })
    );
    render(<CorrelationCostPanel correlationId="corr-1" />);
    expect(screen.getByTestId('correlation-cost-unmetered')).toBeInTheDocument();
    expect(screen.queryByTestId('correlation-cost-total')).not.toBeInTheDocument();
  });

  it('labels a lower bound and names a missing run as a gap', () => {
    useCorrelationCostMock.mockReturnValue(
      state({
        data: response({
          complete: false,
          amountIsLowerBound: true,
          missingExecutionCount: 1,
          missingExecutionIds: ['archived'],
          executionCount: 3,
        }),
      })
    );
    render(<CorrelationCostPanel correlationId="corr-1" />);
    expect(screen.getByTestId('correlation-cost-partial')).toBeInTheDocument();
    expect(screen.getByTestId('correlation-cost-notice-missing')).toHaveTextContent('"count":1');
  });

  it('says when the figure is still moving and why', () => {
    useCorrelationCostMock.mockReturnValue(
      state({ data: response({ final: false, modelCoverage: 'pending' }) })
    );
    render(<CorrelationCostPanel correlationId="corr-1" />);
    expect(screen.getByTestId('correlation-cost-not-final')).toBeInTheDocument();
    expect(screen.getByTestId('correlation-cost-notice-pending')).toBeInTheDocument();
  });

  it('names a ledger gap', () => {
    useCorrelationCostMock.mockReturnValue(
      state({ data: response({ final: false, modelCoverage: 'ledger_gap' }) })
    );
    render(<CorrelationCostPanel correlationId="corr-1" />);
    expect(screen.getByTestId('correlation-cost-notice-ledger-gap')).toBeInTheDocument();
  });

  it('lists priced runs costliest first', () => {
    render(<CorrelationCostPanel correlationId="corr-1" />);
    const runs = screen.getByTestId('correlation-cost-runs');
    expect(runs.textContent!.indexOf('Producer')).toBeLessThan(
      runs.textContent!.indexOf('Consumer')
    );
  });

  it('renders nothing on error — the graph stays useful without it', () => {
    useCorrelationCostMock.mockReturnValue(state({ data: undefined, error: new Error('403') }));
    const { container } = render(<CorrelationCostPanel correlationId="corr-1" />);
    expect(container).toBeEmptyDOMElement();
  });
});
