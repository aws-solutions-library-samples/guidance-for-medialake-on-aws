/**
 * TeamAssignmentPanel reports the team chosen in the picker before it is assigned, so the
 * Assign screen can measure that team's members.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { TeamAssignmentPanel } from '../TeamAssignmentPanel';

const assign = vi.fn();
const teamsFailed = vi.hoisted(() => ({ value: false }));

vi.mock('../../hooks/useTeamHooks', () => ({
  usePermissionSetTeams: () => ({ data: [], isLoading: false }),
  useAssignTeam: () => ({ mutate: assign, isPending: false }),
  useUnassignTeam: () => ({ mutate: vi.fn(), isPending: false }),
}));

vi.mock('@/features/settings/teams/api', () => ({
  useTeams: () => ({
    data: [{ teamId: 'tm-1', name: 'Editors team' }],
    isError: teamsFailed.value,
  }),
}));

vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return {
    ...actual,
    Select: ({
      items,
      onSelectionChange,
      'aria-label': label,
    }: {
      items: Array<{ teamId: string }>;
      onSelectionChange: (key: string) => void;
      'aria-label': string;
    }) => (
      <select
        aria-label={label}
        defaultValue=""
        onChange={(e) => onSelectionChange(e.target.value)}
      >
        <option value="" disabled />
        {items.map((i) => (
          <option key={i.teamId} value={i.teamId}>
            {i.teamId}
          </option>
        ))}
      </select>
    ),
    SelectItem: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  };
});

describe('TeamAssignmentPanel', () => {
  it('reports the chosen team before anything is assigned', async () => {
    const onCandidateChange = vi.fn();
    render(<TeamAssignmentPanel permissionSetId="ps-1" onCandidateChange={onCandidateChange} />);
    expect(onCandidateChange).toHaveBeenLastCalledWith('');

    await userEvent.selectOptions(screen.getByRole('combobox'), 'tm-1');
    expect(onCandidateChange).toHaveBeenLastCalledWith('tm-1');
    expect(assign).not.toHaveBeenCalled();
  });

  it('assigns to the set that beforeAssign resolves', async () => {
    teamsFailed.value = false;
    assign.mockClear();
    const beforeAssign = vi.fn().mockResolvedValue('ps-made');
    render(<TeamAssignmentPanel permissionSetId="" beforeAssign={beforeAssign} />);
    await userEvent.selectOptions(screen.getByRole('combobox'), 'tm-1');
    await userEvent.click(screen.getByRole('button'));
    await vi.waitFor(() =>
      expect(assign).toHaveBeenCalledWith(
        { permissionSetId: 'ps-made', teamName: 'tm-1' },
        expect.anything()
      )
    );
  });

  it('assigns nothing when beforeAssign is rejected', async () => {
    assign.mockClear();
    const beforeAssign = vi.fn().mockRejectedValue(new Error('no set'));
    render(<TeamAssignmentPanel permissionSetId="" beforeAssign={beforeAssign} />);
    await userEvent.selectOptions(screen.getByRole('combobox'), 'tm-1');
    await userEvent.click(screen.getByRole('button'));
    await vi.waitFor(() => expect(beforeAssign).toHaveBeenCalled());
    expect(assign).not.toHaveBeenCalled();
  });

  it('says so when the team list could not be read', () => {
    teamsFailed.value = true;
    render(<TeamAssignmentPanel permissionSetId="ps-1" pickerError="Could not load teams." />);
    expect(screen.getByRole('alert').textContent).toBe('Could not load teams.');
    teamsFailed.value = false;
  });
});
