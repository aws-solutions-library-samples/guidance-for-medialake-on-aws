/**
 * StepErrorDisplay — Unit Tests (failure legibility).
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));

import { StepErrorDisplay } from '../StepErrorDisplay';
import type { StepExecution } from '../../types';

function step(over: Partial<StepExecution>): StepExecution {
  return {
    executionId: 'e1',
    stepName: 's1',
    attempt: 1,
    status: 'failed',
    errorType: 'NodeThrottledError',
    errorMessage: '429 from upstream',
    errorClass: 'throttled',
    classified: true,
    ...over,
  };
}

describe('StepErrorDisplay', () => {
  it('renders the labeled error class for a classified failure', () => {
    render(<StepErrorDisplay step={step({})} />);
    expect(screen.getByTestId('error-class-badge')).toHaveTextContent(
      'PIPELINES.EXECUTIONS.DETAIL.ERROR_CLASSES.THROTTLED'
    );
  });

  it.each([
    ['transient', 'TRANSIENT'],
    ['permanent', 'PERMANENT'],
    ['timeout', 'TIMEOUT'],
    ['contract', 'CONTRACT'],
    ['credential', 'CREDENTIAL'],
    ['stopped', 'STOPPED'],
  ] as const)('renders the %s class label', (errorClass, key) => {
    render(<StepErrorDisplay step={step({ errorClass })} />);
    expect(screen.getByTestId('error-class-badge')).toHaveTextContent(
      `PIPELINES.EXECUTIONS.DETAIL.ERROR_CLASSES.${key}`
    );
  });

  it('renders "unrecognized failure" when classified is false', () => {
    render(
      <StepErrorDisplay
        step={step({ errorType: 'WeirdError', errorClass: null, classified: false })}
      />
    );
    expect(screen.getByTestId('error-class-badge')).toHaveTextContent(
      'PIPELINES.EXECUTIONS.DETAIL.ERROR_CLASSES.UNRECOGNIZED'
    );
  });

  it('renders the error message and raw error type', () => {
    render(<StepErrorDisplay step={step({})} />);
    expect(screen.getByText('429 from upstream')).toBeInTheDocument();
    expect(screen.getByTestId('error-type')).toHaveTextContent('NodeThrottledError');
  });

  it('renders retry state when retried with a known max', () => {
    render(<StepErrorDisplay step={step({})} attemptCount={2} maxAttempts={3} />);
    expect(screen.getByTestId('retry-state')).toHaveTextContent(
      /RETRY_STATE.*"current":2.*"max":3/
    );
  });

  it('falls back to attempts count when max is unknown', () => {
    render(<StepErrorDisplay step={step({})} attemptCount={2} />);
    expect(screen.getByTestId('retry-state')).toHaveTextContent(/ATTEMPTS.*"count":2/);
  });

  it('omits retry state on the first attempt', () => {
    render(<StepErrorDisplay step={step({})} attemptCount={1} />);
    expect(screen.queryByTestId('retry-state')).not.toBeInTheDocument();
  });

  it('renders nothing when the step has no error', () => {
    render(
      <StepErrorDisplay
        step={step({ errorType: undefined, errorMessage: undefined, status: 'succeeded' })}
      />
    );
    expect(screen.queryByTestId('step-error-display')).not.toBeInTheDocument();
  });

  it('says the run continued when the pipeline tolerated the failure', () => {
    render(<StepErrorDisplay step={step({ failureHandled: { handling: 'failure_output' } })} />);
    expect(screen.getByTestId('failure-handled')).toHaveTextContent(
      'PIPELINES.EXECUTIONS.DETAIL.FAILURE_HANDLED.FAILURE_OUTPUT'
    );
  });

  it('names a join that tolerated the failure', () => {
    render(<StepErrorDisplay step={step({ failureHandled: { handling: 'join_tolerated' } })} />);
    expect(screen.getByTestId('failure-handled')).toHaveTextContent('JOIN_TOLERATED');
  });

  it('says nothing extra for an ordinary failure', () => {
    render(<StepErrorDisplay step={step({})} />);
    expect(screen.queryByTestId('failure-handled')).not.toBeInTheDocument();
  });

  it('shows the outcome table of a failed entity batch in the step detail', () => {
    const errorMessage = JSON.stringify({
      errorMessage: '1 of 2 entity operations were rejected.',
      errorType: 'EntityBatchFailed',
      table: [
        {
          ref: 'a',
          operation: 'createEntity',
          entity: 'e1',
          status: 'applied',
          code: '',
          cause: '',
        },
        {
          ref: 'b',
          operation: 'linkEntities',
          entity: 'e2',
          status: 'rejected',
          code: 'NOT_FOUND',
          cause: 'gone',
        },
      ],
    });
    render(<StepErrorDisplay step={step({ errorType: 'NodePermanentError', errorMessage })} />);
    expect(screen.getAllByTestId('outcome-row')).toHaveLength(2);
  });
});
