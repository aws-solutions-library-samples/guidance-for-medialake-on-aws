/**
 * Confirming the blast radius before authorizing it.
 *
 * Every assertion here is about a way a confirmation dialog fails *politely*: naming a
 * count instead of the resources, withholding a consequence until the report, and opening
 * with the destructive action focused so a stray Enter deletes.
 */
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { RollbackConfirmDialog } from '../components/RollbackConfirmDialog';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${JSON.stringify(vars)}` : key,
  }),
}));
vi.mock('@/config/surface', () => ({ surfaceClasses: () => 'surface' }));

function mount(overrides: Partial<Parameters<typeof RollbackConfirmDialog>[0]> = {}) {
  const onClose = vi.fn();
  const onConfirm = vi.fn();
  const result = render(
    <RollbackConfirmDialog
      isOpen
      onClose={onClose}
      onConfirm={onConfirm}
      candidates={['app', 'prompt']}
      {...overrides}
    />
  );
  return { ...result, onClose, onConfirm };
}

describe('the blast radius', () => {
  it('names every resource that will be deleted', async () => {
    // A count is not a blast radius. The *names* are, because the user is the only one who
    // knows whether `app` is the pipeline they care about.
    mount();
    expect(await screen.findByText('app')).toBeInTheDocument();
    expect(screen.getByText('prompt')).toBeInTheDocument();
  });

  it('renders identifiers in mono', async () => {
    mount();
    expect((await screen.findByText('app')).className).toContain('font-mono');
  });

  it('says so rather than implying everything when there is nothing to remove', async () => {
    // Should be unreachable — the server does not offer the action — but an empty list
    // rendered as "everything" would be the worst possible failure of a confirmation.
    mount({ candidates: [] });
    expect(await screen.findByText('templates:ROLLBACK.NOTHING')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'templates:ROLLBACK.CONFIRM' })).toBeDisabled();
  });
});

describe('disclosure before the fact', () => {
  it('discloses that modified resources are retained', async () => {
    mount();
    expect(await screen.findByText('templates:ROLLBACK.RETAINS_MODIFIED')).toBeInTheDocument();
  });

  it('discloses that refusals are reported', async () => {
    mount();
    expect(await screen.findByText('templates:ROLLBACK.REPORTS_REFUSALS')).toBeInTheDocument();
  });

  it('discloses that the job is terminal afterwards', async () => {
    // Each is something a user would otherwise discover from the report, and "we told you
    // afterwards" is not consent.
    mount();
    expect(await screen.findByText('templates:ROLLBACK.TERMINAL_AFTERWARDS')).toBeInTheDocument();
  });
});

describe('the destructive action', () => {
  it('rests focus on cancel, not on roll back', async () => {
    // A dialog that opens with the destructive action focused turns a stray Enter into a
    // deletion.
    mount();
    const cancel = await screen.findByRole('button', { name: 'common:ACTIONS.CANCEL' });
    await waitFor(() => expect(document.activeElement).toBe(cancel));
  });

  it('cancels on Escape', async () => {
    // The safe exit is the reflexive one.
    const { onClose, onConfirm } = mount();
    await screen.findByRole('dialog');
    await userEvent.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalled();
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it('confirms only when the danger button is pressed', async () => {
    const { onConfirm } = mount();
    await userEvent.click(
      await screen.findByRole('button', { name: 'templates:ROLLBACK.CONFIRM' })
    );
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it('traps focus inside the dialog', async () => {
    mount();
    const dialog = await screen.findByRole('dialog');
    for (let i = 0; i < 6; i += 1) {
      await userEvent.tab();
      expect(dialog.contains(document.activeElement)).toBe(true);
    }
  });

  it('is disabled while the request is in flight', async () => {
    mount({ isPending: true });
    expect(
      await screen.findByRole('button', { name: 'templates:ROLLBACK.CONFIRM' })
    ).toBeDisabled();
  });

  it('renders nothing when closed', () => {
    render(
      <RollbackConfirmDialog
        isOpen={false}
        onClose={vi.fn()}
        onConfirm={vi.fn()}
        candidates={['app']}
      />
    );
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});
