/**
 * The progress panel of a connector being created: a progress bar, the current step's
 * label, the list of steps with their marks, and Retry / Delete for a failed creation.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import type { Connector } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, values?: Record<string, unknown>) =>
      values ? `${key}|${Object.values(values).join('/')}` : key,
  }),
}));
vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));

import {
  ConnectorProvisioningBar,
  ConnectorProvisioningPanel,
} from '../components/ConnectorProvisioningPanel';

const connector = (provisioning: Connector['provisioning'], status = 'provisioning') =>
  ({ connectorId: 'c-1', status, provisioning }) as Connector;

const panel = (c: Connector, onRetry = vi.fn(), onDelete = vi.fn()) =>
  render(<ConnectorProvisioningPanel connector={c} onRetry={onRetry} onDelete={onDelete} />);

afterEach(cleanup);

describe('ConnectorProvisioningPanel', () => {
  it('is a progressbar for the steps reached, labelled with the current step', () => {
    panel(connector({ state: 'running', step: 3, totalSteps: 9, stepKey: 'ingestion_queue' }));

    const bar = screen.getByRole('progressbar');
    expect(bar).toHaveAttribute('aria-valuemin', '0');
    expect(bar).toHaveAttribute('aria-valuemax', '100');
    expect(bar).toHaveAttribute('aria-valuenow', '22');
    expect(bar).toHaveAttribute(
      'aria-valuetext',
      expect.stringContaining('CONNECTORS.PROVISIONING.STEPS.INGESTION_QUEUE')
    );
    expect(screen.getByTestId('provisioning-current')).toHaveTextContent(
      'CONNECTORS.PROVISIONING.STEPS.INGESTION_QUEUE'
    );
  });

  it('lists every step with a done, in progress or to do mark', () => {
    panel(connector({ state: 'running', step: 3, totalSteps: 9, stepKey: 'ingestion_queue' }));

    const mark = (n: number) => screen.getByTestId(`provisioning-step-${n}`).dataset.mark;
    expect([1, 2, 3, 4, 9].map(mark)).toEqual(['done', 'done', 'current', 'todo', 'todo']);
    expect(screen.getByTestId('provisioning-step-3')).toHaveAttribute('aria-current', 'step');
    // The first step and the last three are fixed by the contract.
    expect(screen.getByTestId('provisioning-step-1')).toHaveTextContent(
      'CONNECTORS.PROVISIONING.STEPS.RECORD'
    );
    expect(screen.getByTestId('provisioning-step-9')).toHaveTextContent(
      'CONNECTORS.PROVISIONING.STEPS.FINISH'
    );
    // Each mark also reads as text, not only as an icon.
    expect(
      within(screen.getByTestId('provisioning-step-1')).getByText(
        'CONNECTORS.PROVISIONING.MARK_DONE'
      )
    ).toBeInTheDocument();
  });

  it('reads an unknown step key as Step N of M', () => {
    panel(connector({ state: 'running', step: 4, totalSteps: 9, stepKey: 'future_step' }));

    expect(screen.getByTestId('provisioning-current')).toHaveTextContent(
      'CONNECTORS.PROVISIONING.STEP_OF|4/9: CONNECTORS.PROVISIONING.STEP_OF|4/9'
    );
  });

  it('announces the step in a polite live region', () => {
    const { rerender } = panel(
      connector({ state: 'running', step: 2, totalSteps: 9, stepKey: 'dead_letter_queue' })
    );
    const live = screen.getByTestId('provisioning-live');
    expect(live).toHaveAttribute('role', 'status');
    expect(live).toHaveAttribute('aria-live', 'polite');
    expect(live).toHaveTextContent('CONNECTORS.PROVISIONING.STEPS.DEAD_LETTER_QUEUE');

    rerender(
      <ConnectorProvisioningPanel
        connector={connector({
          state: 'running',
          step: 3,
          totalSteps: 9,
          stepKey: 'ingestion_queue',
        })}
        onRetry={vi.fn()}
        onDelete={vi.fn()}
      />
    );
    expect(screen.getByTestId('provisioning-live')).toHaveTextContent(
      'CONNECTORS.PROVISIONING.STEPS.INGESTION_QUEUE'
    );
  });

  it('respects reduced motion: the spinner turns only under motion-safe', () => {
    panel(connector({ state: 'running', step: 2, totalSteps: 9, stepKey: 'dead_letter_queue' }));

    const spinner = screen.getByTestId('provisioning-step-spinner');
    expect(spinner.getAttribute('class')).toContain('motion-safe:animate-spin');
    expect(spinner.getAttribute('class')).not.toMatch(/(^|\s)animate-spin/);
  });

  it('shows an indeterminate bar when the record has no progress yet', () => {
    panel(connector(undefined));

    expect(screen.getByRole('progressbar')).not.toHaveAttribute('aria-valuenow');
  });

  it('offers no Retry or Delete while it runs', () => {
    panel(connector({ state: 'running', step: 2, totalSteps: 9, stepKey: 'dead_letter_queue' }));

    expect(screen.queryByTestId('provisioning-retry')).toBeNull();
    expect(screen.queryByTestId('provisioning-delete')).toBeNull();
  });

  it('shows the error code and message of a failed creation, with Retry and Delete', () => {
    const onRetry = vi.fn();
    const onDelete = vi.fn();
    panel(
      connector(
        {
          state: 'failed',
          step: 4,
          totalSteps: 9,
          stepKey: 'queue_worker_role',
          error: { code: 'ROLE_FAILED', message: 'The role could not be created' },
        },
        'error'
      ),
      onRetry,
      onDelete
    );

    const error = screen.getByTestId('provisioning-error');
    expect(error).toHaveTextContent('ROLE_FAILED');
    expect(error).toHaveTextContent('The role could not be created');
    expect(screen.getByTestId('provisioning-step-4').dataset.mark).toBe('failed');

    fireEvent.click(screen.getByTestId('provisioning-retry'));
    fireEvent.click(screen.getByTestId('provisioning-delete'));
    expect(onRetry).toHaveBeenCalledTimes(1);
    expect(onDelete).toHaveBeenCalledTimes(1);
  });
});

describe('ConnectorProvisioningBar', () => {
  it('is a small progressbar with "Setting up… step N of M"', () => {
    render(
      <ConnectorProvisioningBar
        label="Setup"
        provisioning={{ state: 'running', step: 5, totalSteps: 9, stepKey: 'worker_functions' }}
      />
    );

    expect(screen.getByRole('progressbar', { name: 'Setup' })).toHaveAttribute(
      'aria-valuenow',
      '44'
    );
    expect(screen.getByText('CONNECTORS.PROVISIONING.LIST_SETTING_UP|5/9')).toBeInTheDocument();
  });
});
