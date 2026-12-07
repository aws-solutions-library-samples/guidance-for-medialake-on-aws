/**
 * TeamPicker — the agent forms choose a team by name, not by typing its id.
 *
 *  - lists active teams by friendly name and emits the team id;
 *  - inactive teams are not offered;
 *  - a set id the list does not contain stays selectable, so opening the form
 *    never drops an existing assignment;
 *  - the team is optional, so the selection can be cleared.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

const mockUseTeams = vi.fn();
vi.mock('@/features/settings/teams/api', () => ({
  useTeams: () => mockUseTeams(),
}));

import { TeamPicker } from '../TeamPicker';

const TEAMS = [
  { teamId: 'tm-editorial', name: 'Editorial', status: 'active' },
  { teamId: 'tm-loc', name: 'Localization', status: 'active' },
  { teamId: 'tm-old', name: 'Disbanded', status: 'deleted' },
];

describe('TeamPicker', () => {
  beforeEach(() => {
    mockUseTeams.mockReturnValue({ data: TEAMS, isLoading: false });
  });

  it('offers active teams by name and emits the id', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<TeamPicker value="" onChange={onChange} />);

    await user.click(screen.getByRole('button', { name: /TEAM_PICKER\.LABEL/ }));
    expect(screen.getByRole('option', { name: 'Editorial' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'Disbanded' })).not.toBeInTheDocument();
    // No raw ids anywhere in the list.
    expect(screen.queryByRole('option', { name: /tm-/ })).not.toBeInTheDocument();

    await user.click(screen.getByRole('option', { name: 'Localization' }));
    expect(onChange).toHaveBeenCalledWith('tm-loc');
  });

  it('keeps an unlisted current team selectable under its id', async () => {
    render(<TeamPicker value="tm-ghost" onChange={vi.fn()} />);
    expect(screen.getByRole('button', { name: /TEAM_PICKER\.LABEL/ })).toHaveTextContent(
      'tm-ghost'
    );
  });

  it('clears the selection, because a team is optional', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<TeamPicker value="tm-editorial" onChange={onChange} />);

    await user.click(screen.getByTestId('team-picker-clear'));
    expect(onChange).toHaveBeenCalledWith('');
  });

  it('shows no clear affordance when nothing is selected', () => {
    render(<TeamPicker value="" onChange={vi.fn()} />);
    expect(screen.queryByTestId('team-picker-clear')).not.toBeInTheDocument();
  });

  // The edit form locks the team (the update API has no team field). A locked
  // picker must not dangle a "Clear" button that the shared Select would otherwise
  // render regardless of `isDisabled`.
  it('offers neither selection nor clear when disabled', () => {
    render(<TeamPicker value="tm-editorial" onChange={vi.fn()} isDisabled />);
    expect(screen.getByRole('button', { name: /TEAM_PICKER\.LABEL/ })).toBeDisabled();
    expect(screen.queryByTestId('team-picker-clear')).not.toBeInTheDocument();
  });
});
