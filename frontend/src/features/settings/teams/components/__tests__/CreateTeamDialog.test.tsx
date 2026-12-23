/**
 * CreateTeamDialog — picked permission sets are granted through the guarded
 * assignment path once the team exists.
 *
 * The team record's own `assignedPermissionSets` column grants nothing, so the
 * dialog must call POST /permissions/{ps}/teams for each picked set after
 * POST /teams returns the new team id. Partial failures are reported to the admin.
 */

import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { CreateTeamDialog } from '../CreateTeamDialog';

const { createMutate, assignMutateAsync, toastSuccess, toastWarning, state } = vi.hoisted(() => ({
  createMutate: vi.fn(),
  assignMutateAsync: vi.fn(),
  toastSuccess: vi.fn(),
  toastWarning: vi.fn(),
  state: { picked: [] as string[] },
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));
vi.mock('../../api', () => ({
  useCreateTeam: () => ({ mutate: createMutate, isPending: false }),
  useAssignTeamPermissionSets: () => ({ mutateAsync: assignMutateAsync, isPending: false }),
}));
vi.mock('../PermissionSetPicker', () => ({
  // Stand-in: a button that "picks" whatever the test put in `picked`.
  PermissionSetPicker: ({ onChange }: { onChange: (ids: string[]) => void }) => (
    <button type="button" onClick={() => onChange(state.picked)}>
      pick-sets
    </button>
  ),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  toast: { success: toastSuccess, warning: toastWarning, error: vi.fn() },
}));

function fillAndSubmit() {
  fireEvent.change(screen.getByLabelText('common:LABELS.NAME'), { target: { value: 'QA' } });
  fireEvent.click(screen.getByText('pick-sets'));
  fireEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.CREATE' }));
}

beforeEach(() => {
  vi.clearAllMocks();
  state.picked = [];
  createMutate.mockImplementation((_input, opts) =>
    opts.onSuccess({ teamId: 'team_new', creatorMembershipFailed: false })
  );
  assignMutateAsync.mockResolvedValue({ failed: [] });
});

describe('CreateTeamDialog permission-set grants', () => {
  it('assigns each picked set to the new team through the guarded path', async () => {
    state.picked = ['ps-a', 'ps-b'];
    const onClose = vi.fn();
    render(<CreateTeamDialog isOpen onClose={onClose} />);
    fillAndSubmit();
    await waitFor(() =>
      expect(assignMutateAsync).toHaveBeenCalledWith({
        teamId: 'team_new',
        permissionSetIds: ['ps-a', 'ps-b'],
      })
    );
    await waitFor(() => expect(toastSuccess).toHaveBeenCalledWith('TEAMS.CREATE_SUCCESS'));
    expect(toastWarning).not.toHaveBeenCalled();
    // The team is created from the typed name, and the dialog closes afterwards.
    expect(createMutate).toHaveBeenCalledTimes(1);
    expect(createMutate.mock.calls[0][0]).toMatchObject({ name: 'QA' });
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('does not call the assignment path when nothing was picked', async () => {
    render(<CreateTeamDialog isOpen onClose={vi.fn()} />);
    fillAndSubmit();
    await waitFor(() => expect(toastSuccess).toHaveBeenCalled());
    expect(assignMutateAsync).not.toHaveBeenCalled();
  });

  it('warns with the number of sets that could not be assigned', async () => {
    state.picked = ['ps-a', 'ps-platform'];
    assignMutateAsync.mockResolvedValue({ failed: ['ps-platform'] });
    render(<CreateTeamDialog isOpen onClose={vi.fn()} />);
    fillAndSubmit();
    await waitFor(() =>
      expect(toastWarning).toHaveBeenCalledWith('TEAMS.CREATE_ASSIGN_SETS_FAILED:{"count":1}')
    );
    expect(toastSuccess).not.toHaveBeenCalled();
  });
});
