/**
 * ExecutionCostPanel — Unit Tests.
 *
 * A cost number that overstates its certainty is worse than no number, so these
 * tests pin the qualifications rather than the layout:
 *
 * - "nothing was metered" NEVER renders as $0.00 (that would claim the run was free);
 * - an incomplete total is labelled a MINIMUM and the unpriced services are named;
 * - the price book version is always on screen, because it is the basis of the figure;
 * - sub-cent step costs are not rounded to $0.00, which would make the whole
 *   per-step breakdown useless.
 */

import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));

const { useExecutionCostMock } = vi.hoisted(() => ({ useExecutionCostMock: vi.fn() }));

vi.mock('../../api/executions', () => ({
  useExecutionCost: useExecutionCostMock,
}));

import { ExecutionCostPanel } from '../ExecutionCostPanel';
import { formatUsd } from '../stepInspectorModel';
import type { ExecutionCostResponse } from '../../api/executions';

function response(overrides: Partial<ExecutionCostResponse> = {}): ExecutionCostResponse {
  return {
    executionId: 'e1',
    priceBookVersion: '2026-07-01',
    priceBookRegion: 'us-east-1',
    currency: 'USD',
    totalCostUsd: 1.23,
    stepCostUsd: 1.23,
    modelCostUsd: null,
    metered: true,
    complete: true,
    unpricedServices: [],
    modelInvocationCount: 0,
    modelUnpricedCount: 0,
    modelInvocations: [],
    topContributors: [{ stepName: 'transcode', attempt: 0, costUsd: 1.2 }],
    steps: [],
    ...overrides,
  };
}

function state(overrides: Record<string, unknown> = {}) {
  return { data: response(), isLoading: false, error: null, ...overrides };
}

describe('ExecutionCostPanel', () => {
  beforeEach(() => {
    useExecutionCostMock.mockReset();
    useExecutionCostMock.mockReturnValue(state());
  });

  it('shows the total', () => {
    render(<ExecutionCostPanel executionId="e1" />);
    expect(screen.getByTestId('cost-total')).toHaveTextContent('$1.23');
  });

  it('always shows the price book version and region as the basis', () => {
    // A figure with no stated basis cannot be reproduced or disputed.
    render(<ExecutionCostPanel executionId="e1" />);
    expect(screen.getByTestId('cost-basis')).toHaveTextContent('2026-07-01');
    expect(screen.getByTestId('cost-basis')).toHaveTextContent('us-east-1');
  });

  it('reports an unmetered run instead of rendering $0.00', () => {
    useExecutionCostMock.mockReturnValue(
      state({ data: response({ metered: false, totalCostUsd: null }) })
    );
    render(<ExecutionCostPanel executionId="e1" />);

    expect(screen.getByTestId('cost-unmetered')).toBeInTheDocument();
    expect(screen.queryByTestId('cost-total')).not.toBeInTheDocument();
  });

  it('labels a partial total as a minimum', () => {
    useExecutionCostMock.mockReturnValue(state({ data: response({ complete: false }) }));
    render(<ExecutionCostPanel executionId="e1" />);
    expect(screen.getByTestId('cost-partial')).toBeInTheDocument();
  });

  it('names the services that had no rate', () => {
    // Naming them turns "the total might be low" into something fixable.
    useExecutionCostMock.mockReturnValue(
      state({
        data: response({
          complete: false,
          unpricedServices: [{ service: 'some-new-service', unit: 'widget' }],
        }),
      })
    );
    render(<ExecutionCostPanel executionId="e1" />);
    expect(screen.getByTestId('cost-unpriced')).toHaveTextContent('some-new-service/widget');
  });

  it('does not show an unpriced notice when everything was priced', () => {
    render(<ExecutionCostPanel executionId="e1" />);
    expect(screen.queryByTestId('cost-unpriced')).not.toBeInTheDocument();
  });

  it('shows model spend as its own line when the run invoked models', () => {
    // A different authority than the step meters — the Models Service priced each
    // call — so it is named separately rather than folded into the step figure.
    useExecutionCostMock.mockReturnValue(
      state({
        data: response({
          totalCostUsd: 1.98,
          stepCostUsd: 1.23,
          modelCostUsd: 0.75,
          modelInvocationCount: 3,
        }),
      })
    );
    render(<ExecutionCostPanel executionId="e1" />);
    expect(screen.getByTestId('cost-model-total')).toHaveTextContent('$0.75');
    expect(screen.getByTestId('cost-model-spend')).toHaveTextContent('"count":3');
    expect(screen.queryByTestId('cost-model-unpriced')).not.toBeInTheDocument();
  });

  it('omits the model line when no invocation was attributed', () => {
    render(<ExecutionCostPanel executionId="e1" />);
    expect(screen.queryByTestId('cost-model-spend')).not.toBeInTheDocument();
  });

  it('names unpriced model invocations as a hole in the total', () => {
    // unpricedServices is a price-book concept and would never name these.
    useExecutionCostMock.mockReturnValue(
      state({
        data: response({
          complete: false,
          modelCostUsd: 0.5,
          modelInvocationCount: 2,
          modelUnpricedCount: 1,
        }),
      })
    );
    render(<ExecutionCostPanel executionId="e1" />);
    expect(screen.getByTestId('cost-partial')).toBeInTheDocument();
    expect(screen.getByTestId('cost-model-unpriced')).toHaveTextContent('"count":1');
  });

  it('lists the costliest steps', () => {
    render(<ExecutionCostPanel executionId="e1" />);
    expect(screen.getByTestId('cost-top-steps')).toHaveTextContent('transcode');
  });

  it('shows a loading state', () => {
    useExecutionCostMock.mockReturnValue(state({ data: undefined, isLoading: true }));
    render(<ExecutionCostPanel executionId="e1" />);
    expect(screen.getByRole('status', { hidden: true })).toBeInTheDocument();
  });

  it('renders nothing on failure — cost is a secondary lens', () => {
    useExecutionCostMock.mockReturnValue(state({ data: undefined, error: new Error('boom') }));
    const { container } = render(<ExecutionCostPanel executionId="e1" />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('formatUsd', () => {
  it('does not round a sub-cent step cost to $0.00', () => {
    // Most single steps cost fractions of a cent; rounding to 2dp would make the
    // per-step breakdown a column of zeroes.
    expect(formatUsd(0.0000133)).toBe('$0.000013');
  });

  it('uses four decimals between a cent and a dollar', () => {
    expect(formatUsd(0.0525)).toBe('$0.0525');
  });

  it('uses ordinary currency formatting above a dollar', () => {
    expect(formatUsd(12.3456)).toBe('$12.35');
  });

  it('renders an exact zero plainly', () => {
    expect(formatUsd(0)).toBe('$0.00');
  });
});
