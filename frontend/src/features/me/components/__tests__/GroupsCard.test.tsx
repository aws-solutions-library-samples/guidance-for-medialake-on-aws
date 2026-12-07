/**
 * Tests for GroupsCard component.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, string>) => (opts?.group ? `${key} ${opts.group}` : key),
  }),
}));

import { GroupsCard } from '../GroupsCard';
import type { MeProfile } from '../../types/me.types';

const profileWithGroups: MeProfile = {
  userId: 'u1',
  email: 'test@example.com',
  displayName: 'Test',
  mfaEnabled: false,
  groups: [
    { id: 'g1', name: 'Editors' },
    { id: 'g2', name: 'Reviewers' },
  ],
};

const profileNoGroups: MeProfile = {
  userId: 'u1',
  email: 'test@example.com',
  displayName: 'Test',
  mfaEnabled: false,
  groups: [],
};

describe('GroupsCard', () => {
  it('renders group names as chips', () => {
    render(<GroupsCard profile={profileWithGroups} isLoading={false} />);

    // Groups appear in both chips and permissions sections
    expect(screen.getAllByText('Editors').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('Reviewers').length).toBeGreaterThanOrEqual(1);
  });

  it('shows empty state when no groups', () => {
    render(<GroupsCard profile={profileNoGroups} isLoading={false} />);

    expect(screen.getByText('PROFILE.NO_GROUP_MEMBERSHIPS')).toBeInTheDocument();
  });

  it('renders section headings', () => {
    render(<GroupsCard profile={profileWithGroups} isLoading={false} />);

    expect(screen.getByText('PROFILE.TEAMS')).toBeInTheDocument();
    expect(screen.getByText('PROFILE.PERMISSION_SETS')).toBeInTheDocument();
  });

  it('has correct aria-label', () => {
    render(<GroupsCard profile={profileWithGroups} isLoading={false} />);

    expect(screen.getByRole('region', { name: /PROFILE.TEAMS_SECTION/i })).toBeInTheDocument();
  });
});
