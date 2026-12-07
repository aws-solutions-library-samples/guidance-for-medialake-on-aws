import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { UserSummary } from '../types/users.types';

const updateMutate = vi.fn();
const addMutate = vi.fn();
const removeMutate = vi.fn();
const mockCan = vi.fn().mockReturnValue(true);

vi.mock('../api', () => ({
  useUpdateUser: () => ({ mutate: updateMutate, isPending: false }),
  useUserTeams: () => ({
    data: [{ teamId: 'team_editors', teamName: 'Editors' }],
    isLoading: false,
    isError: false,
  }),
  useAvailableTeams: () => ({
    data: [
      { teamId: 'team_editors', name: 'Editors', department: '' },
      { teamId: 'team_viewers', name: 'Viewers', department: '' },
    ],
  }),
  useAddUserToTeams: () => ({ mutate: addMutate, isPending: false }),
  useRemoveUserFromTeam: () => ({ mutate: removeMutate, isPending: false }),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts?.team ? `${key}:${String(opts.team)}` : key,
  }),
}));

vi.mock('@/authorization', () => ({ usePermission: () => ({ can: mockCan }) }));

const { UserDetailsDrawer } = await import('../components/UserDetailsDrawer');

const user: UserSummary = {
  userId: 'u-1',
  email: 'ada@example.com',
  givenName: 'Ada',
  familyName: 'Lovelace',
  userStatus: 'CONFIRMED',
  enabled: true,
  createdAt: '2026-01-01T00:00:00Z',
  updatedAt: '2026-01-01T00:00:00Z',
} as UserSummary;

describe('UserDetailsDrawer', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockCan.mockReturnValue(true);
  });

  it('shows the tenant teams the user is in and lets an admin remove one', async () => {
    render(<UserDetailsDrawer user={user} onClose={vi.fn()} />);
    expect(await screen.findByText('Editors')).toBeInTheDocument();
    await userEvent
      .setup()
      .click(screen.getByRole('button', { name: 'USERS.DETAILS.REMOVE_TEAM:Editors' }));
    expect(removeMutate).toHaveBeenCalledWith('team_editors', expect.anything());
  });

  it('saves an edited name with only the changed values trimmed', async () => {
    render(<UserDetailsDrawer user={user} onClose={vi.fn()} />);
    const ue = userEvent.setup();
    const first = screen.getByRole('textbox', { name: 'USERS.FIRST_NAME' });
    await ue.clear(first);
    await ue.type(first, ' Augusta ');
    await ue.click(screen.getByRole('button', { name: 'common:ACTIONS.SAVE' }));
    expect(updateMutate).toHaveBeenCalledWith(
      { givenName: 'Augusta', familyName: 'Lovelace' },
      expect.anything()
    );
  });

  it('is read-only without users:update', async () => {
    mockCan.mockReturnValue(false);
    render(<UserDetailsDrawer user={user} onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByText('Editors')).toBeInTheDocument());
    expect(screen.queryByRole('button', { name: 'common:ACTIONS.SAVE' })).toBeNull();
    expect(screen.queryByRole('button', { name: /REMOVE_TEAM/ })).toBeNull();
    expect(screen.getByRole('textbox', { name: 'USERS.FIRST_NAME' })).toBeDisabled();
  });
});
