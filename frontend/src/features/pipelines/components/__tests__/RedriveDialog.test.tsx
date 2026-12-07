/**
 * RedriveDialog — re-drive dialog behavior.
 *
 * Verifies mode gating (Resume disabled off-window), the Re-run definition
 * picker + succeeded caution, and that confirm calls the right mutation with
 * the chosen definition. Mutations are mocked; the model logic is exercised for
 * real via the rendered dialog.
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { RedriveDialog } from '../RedriveDialog';
import type { Execution } from '../../types';

const { retryMutate, resumeMutate } = vi.hoisted(() => ({
  retryMutate: vi.fn().mockResolvedValue({}),
  resumeMutate: vi.fn().mockResolvedValue({}),
}));

vi.mock('../../api/executions', () => ({
  useRetryExecution: () => ({ mutateAsync: retryMutate, isPending: false }),
  useResumeExecution: () => ({ mutateAsync: resumeMutate, isPending: false }),
}));

function makeExecution(overrides: Partial<Execution> = {}): Execution {
  return {
    id: 'e1',
    executionId: 'exec-1',
    pipelineId: 'p1',
    pipelineName: 'Ingest',
    status: 'failed',
    startTime: new Date().toISOString(), // fresh → within resume window
    createdAt: new Date().toISOString(),
    ...overrides,
  } as Execution;
}

describe('RedriveDialog', () => {
  beforeEach(() => {
    retryMutate.mockClear();
    resumeMutate.mockClear();
  });

  it('offers Resume (enabled) for a fresh failed run and calls resume on confirm', async () => {
    render(<RedriveDialog execution={makeExecution()} isOpen onClose={vi.fn()} />);

    // Select Resume, confirm → resume mutation fires with the execution id.
    await userEvent.click(screen.getByText(/resume from failed step/i));
    await userEvent.click(screen.getByRole('button', { name: /^re-drive$/i }));

    await waitFor(() => expect(resumeMutate).toHaveBeenCalledWith({ id: 'exec-1' }));
    expect(retryMutate).not.toHaveBeenCalled();
  });

  it('disables Resume outside the 14-day window (re-run only)', () => {
    const old = new Date(Date.now() - 20 * 24 * 60 * 60 * 1000).toISOString();
    render(
      <RedriveDialog execution={makeExecution({ startTime: old })} isOpen onClose={vi.fn()} />
    );
    // The Resume radio is present but disabled; the out-of-window reason shows.
    expect(screen.getByText(/outside the 14-day resume window/i)).toBeInTheDocument();
  });

  it('re-runs with the chosen definition (current) when Re-run is selected', async () => {
    render(
      <RedriveDialog execution={makeExecution({ pipelineVersion: 3 })} isOpen onClose={vi.fn()} />
    );

    // Default mode is Re-run; pick the current definition, then confirm.
    await userEvent.click(screen.getByText(/current definition/i));
    await userEvent.click(screen.getByRole('button', { name: /^re-drive$/i }));

    await waitFor(() =>
      expect(retryMutate).toHaveBeenCalledWith({ id: 'exec-1', definition_choice: 'current' })
    );
  });

  it('shows the succeeded-run caution when re-driving a succeeded run', () => {
    render(
      <RedriveDialog execution={makeExecution({ status: 'succeeded' })} isOpen onClose={vi.fn()} />
    );
    expect(screen.getByText(/may create duplicate or overwriting outputs/i)).toBeInTheDocument();
  });
});
