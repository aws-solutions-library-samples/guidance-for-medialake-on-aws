/**
 * PipelineRunAsControl: who a pipeline's collection steps act as when nobody
 * started the run. The server decides who may set what; these tests cover what
 * the control sends and that it never turns a stored value into another one.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options?.id ? `${key}:${String(options.id)}` : key,
  }),
}));

const teams = vi.hoisted(() => ({
  data: [] as Array<{ teamId: string; name: string; status: string }>,
}));

vi.mock('@/features/settings/teams/api', () => ({
  useTeams: () => ({ data: teams.data }),
}));

import { PipelineRunAsControl } from '../components/PipelineRunAsControl';
import { runAsChoice } from '../utils/runAsChoice';

const ME = 'user-alice';

beforeEach(() => {
  teams.data = [
    { teamId: 'news', name: 'News', status: 'active' },
    { teamId: 'sport', name: 'Sport', status: 'active' },
    { teamId: 'old', name: 'Old', status: 'archived' },
  ];
});

describe('runAsChoice', () => {
  it('reads no run-as as the pipeline itself', () => {
    expect(runAsChoice(null, ME)).toBe('__ITSELF__');
    expect(runAsChoice(undefined, ME)).toBe('__ITSELF__');
  });

  it('tells the signed-in person from another user', () => {
    expect(runAsChoice({ kind: 'user', id: ME }, ME)).toBe('__ME__');
    expect(runAsChoice({ kind: 'user', id: 'user-bob' }, ME)).toBe('__OTHER_USER__');
    // Signed out or unknown: a stored user is never shown as "Me".
    expect(runAsChoice({ kind: 'user', id: ME }, undefined)).toBe('__OTHER_USER__');
  });

  it('reads a team as a team', () => {
    expect(runAsChoice({ kind: 'team', id: 'news' }, ME)).toBe('__TEAM__');
  });
});

describe('PipelineRunAsControl', () => {
  it('says what the pipeline itself can reach, and that a starter always wins', () => {
    render(<PipelineRunAsControl runAs={null} currentUserId={ME} onChange={vi.fn()} />);
    expect(screen.getByText('PIPELINES.RUN_AS.NOTE_ITSELF')).toBeInTheDocument();
    expect(screen.getByText('PIPELINES.RUN_AS.STARTER_NOTE')).toBeInTheDocument();
    expect(screen.getByText('PIPELINES.RUN_AS.EFFECT_NOTE')).toBeInTheDocument();
    // The guard applies only while a run-as is set.
    expect(screen.queryByText('PIPELINES.RUN_AS.GUARD_NOTE')).not.toBeInTheDocument();
  });

  it('explains the guard while a run-as is set', () => {
    render(
      <PipelineRunAsControl
        runAs={{ kind: 'user', id: ME }}
        currentUserId={ME}
        onChange={vi.fn()}
      />
    );
    expect(screen.getByText('PIPELINES.RUN_AS.NOTE_USER')).toBeInTheDocument();
    expect(screen.getByText('PIPELINES.RUN_AS.GUARD_NOTE')).toBeInTheDocument();
  });

  it('has no waiting state: a save is the whole change', () => {
    render(<PipelineRunAsControl runAs={null} currentUserId={ME} onChange={vi.fn()} />);
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('sends the signed-in person for "Me"', async () => {
    const onChange = vi.fn();
    render(<PipelineRunAsControl runAs={null} currentUserId={ME} onChange={onChange} />);
    await userEvent.click(screen.getByRole('button', { name: /PIPELINES\.RUN_AS\.LABEL/ }));
    await userEvent.click(screen.getByRole('option', { name: 'PIPELINES.RUN_AS.ME' }));
    expect(onChange).toHaveBeenCalledWith({ kind: 'user', id: ME });
  });

  it('sends the first active team for "A team", never a team with no id', async () => {
    const onChange = vi.fn();
    render(<PipelineRunAsControl runAs={null} currentUserId={ME} onChange={onChange} />);
    await userEvent.click(screen.getByRole('button', { name: /PIPELINES\.RUN_AS\.LABEL/ }));
    await userEvent.click(screen.getByRole('option', { name: 'PIPELINES.RUN_AS.TEAM' }));
    expect(onChange).toHaveBeenCalledWith({ kind: 'team', id: 'news' });
  });

  it('changes nothing for "A team" when there is no team to pick', async () => {
    teams.data = [];
    const onChange = vi.fn();
    render(<PipelineRunAsControl runAs={null} currentUserId={ME} onChange={onChange} />);
    await userEvent.click(screen.getByRole('button', { name: /PIPELINES\.RUN_AS\.LABEL/ }));
    await userEvent.click(screen.getByRole('option', { name: 'PIPELINES.RUN_AS.TEAM' }));
    expect(onChange).not.toHaveBeenCalled();
  });

  it('sends null to clear it', async () => {
    const onChange = vi.fn();
    render(
      <PipelineRunAsControl
        runAs={{ kind: 'team', id: 'news' }}
        currentUserId={ME}
        onChange={onChange}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: /PIPELINES\.RUN_AS\.LABEL/ }));
    await userEvent.click(screen.getByRole('option', { name: 'PIPELINES.RUN_AS.ITSELF' }));
    expect(onChange).toHaveBeenCalledWith(null);
  });

  it('keeps another user shown and does not offer one otherwise', async () => {
    const { unmount } = render(
      <PipelineRunAsControl
        runAs={{ kind: 'user', id: 'user-bob' }}
        currentUserId={ME}
        onChange={vi.fn()}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: /PIPELINES\.RUN_AS\.LABEL/ }));
    expect(
      screen.getByRole('option', { name: 'PIPELINES.RUN_AS.OTHER_USER:user-bob' })
    ).toBeInTheDocument();
    unmount();

    render(<PipelineRunAsControl runAs={null} currentUserId={ME} onChange={vi.fn()} />);
    await userEvent.click(screen.getByRole('button', { name: /PIPELINES\.RUN_AS\.LABEL/ }));
    expect(screen.queryByRole('option', { name: /OTHER_USER/ })).not.toBeInTheDocument();
  });

  it('offers no "Me" to someone with no id', async () => {
    render(<PipelineRunAsControl runAs={null} currentUserId={undefined} onChange={vi.fn()} />);
    await userEvent.click(screen.getByRole('button', { name: /PIPELINES\.RUN_AS\.LABEL/ }));
    expect(screen.queryByRole('option', { name: 'PIPELINES.RUN_AS.ME' })).not.toBeInTheDocument();
  });
});
