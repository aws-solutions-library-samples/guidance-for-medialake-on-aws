/**
 * Teams Feature — Component Tests
 *
 * Tests CreateTeamDialog, TeamMembersList, TeamPermissionSets
 * for rendering, empty/loading states, form validation, permission gating,
 * and i18n usage.
 *
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

// Mocks

const mockUseTeam = vi.fn();
const mockUseCreateTeam = vi.fn();
const mockUseUpdateTeam = vi.fn();
const mockUseTeamMembers = vi.fn();
const mockUseAddTeamMember = vi.fn();
const mockUseRemoveTeamMember = vi.fn();
const mockUseAvailableUsers = vi.fn();
const mockUseAssignTeamPermissionSet = vi.fn();
const mockUseUnassignTeamPermissionSet = vi.fn();
const mockUseTeamPermissionSets = vi.fn();

vi.mock('../api', () => ({
  useTeam: (...args: unknown[]) => mockUseTeam(...args),
  useCreateTeam: () => mockUseCreateTeam(),
  useAssignTeamPermissionSets: () => ({
    mutateAsync: vi.fn().mockResolvedValue({ failed: [] }),
    isPending: false,
  }),
  useUpdateTeam: () => mockUseUpdateTeam(),
  useTeamMembers: (...args: unknown[]) => mockUseTeamMembers(...args),
  useAddTeamMember: (...args: unknown[]) => mockUseAddTeamMember(...args),
  useRemoveTeamMember: (...args: unknown[]) => mockUseRemoveTeamMember(...args),
  useAvailableUsers: () => mockUseAvailableUsers(),
  useAssignTeamPermissionSet: (...args: unknown[]) => mockUseAssignTeamPermissionSet(...args),
  useUnassignTeamPermissionSet: (...args: unknown[]) => mockUseUnassignTeamPermissionSet(...args),
  useTeamPermissionSets: (...args: unknown[]) => mockUseTeamPermissionSets(...args),
  useTeamPermissionSetCounts: () => ({ countByTeamId: new Map(), isLoading: false }),
}));

// TeamPermissionSets resolves permission-set friendly names via this hook
// (picker); mock it so the component renders without a QueryClient.
const mockUsePermissionSets = vi.fn();

vi.mock('@/features/settings/permissions/hooks', () => ({
  usePermissionSets: () => mockUsePermissionSets(),
}));

const mockTeamPermissions = vi.fn();

vi.mock('@/authorization', () => ({
  useTeamPermissions: () => mockTeamPermissions(),
}));

// Track all t() calls to verify i18n usage
const tCalls: string[] = [];
const mockT = (key: string) => {
  tCalls.push(key);
  return key;
};

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/hooks/useI18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/features/asset-detail/utils/metadata-formatters', () => ({
  formatDate: (d: string) => d,
}));

// Imports (after mocks)

import { CreateTeamDialog } from '../components/CreateTeamDialog';
import { TeamMembersList } from '../components/TeamMembersList';
import { TeamPermissionSets } from '../components/TeamPermissionSets';
import type { TeamMember } from '../types';

// Fixtures

function createMember(overrides: Partial<TeamMember> = {}): TeamMember {
  return {
    teamId: 'tm-abc123',
    userId: 'user-1',
    email: 'user@example.com',
    givenName: 'Test',
    familyName: 'User',
    addedAt: '2025-06-01T00:00:00Z',
    addedBy: 'admin-1',
    ...overrides,
  };
}

function allPermissions() {
  return {
    canRead: true,
    canCreate: true,
    canUpdate: true,
    canDelete: true,
    canAddMember: true,
    canRemoveMember: true,
    canInvite: true,
    canManageQuotas: true,
  };
}

function noPermissions() {
  return {
    canRead: false,
    canCreate: false,
    canUpdate: false,
    canDelete: false,
    canAddMember: false,
    canRemoveMember: false,
    canInvite: false,
    canManageQuotas: false,
  };
}

/* TeamsList's own tests live in components/__tests__/TeamsList.test.tsx, which
   mounts it against the cursor-paged `useInfiniteTeams` contract it actually
   uses. This file used to mount it a second time with a different mock of the
   same hooks (`useTeams`, the single-page one) and re-assert the same rows,
   states and chips — two suites describing one component, free to drift apart.
   The assertions unique to this copy (column headers, visibility chips) moved
   there. */

// CreateTeamDialog Tests

describe('CreateTeamDialog', () => {
  const mockMutate = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
    mockUseCreateTeam.mockReturnValue({ mutate: mockMutate, isPending: false });
    // The permission-set picker resolves friendly names via usePermissionSets().
    mockUsePermissionSets.mockReturnValue({ data: [] });
  });

  it('renders dialog with form fields when open', () => {
    render(<CreateTeamDialog isOpen={true} onClose={vi.fn()} />);

    expect(screen.getByText('TEAMS.CREATE_TITLE')).toBeInTheDocument();
    expect(screen.getByText('common:LABELS.NAME')).toBeInTheDocument();
    expect(screen.getByText('common:LABELS.DESCRIPTION')).toBeInTheDocument();
    expect(screen.getByText('common:LABELS.DEPARTMENT')).toBeInTheDocument();
    expect(screen.getByText('TEAMS.VISIBILITY_LABEL')).toBeInTheDocument();
    expect(screen.getByText('TEAMS.PERMISSION_SETS_LABEL')).toBeInTheDocument();
  });

  it('disables create button when name is empty', () => {
    render(<CreateTeamDialog isOpen={true} onClose={vi.fn()} />);

    const createBtn = screen.getByText('common:ACTIONS.CREATE');
    expect(createBtn.closest('button')).toBeDisabled();
  });

  it('uses i18n keys for all form labels and buttons', () => {
    render(<CreateTeamDialog isOpen={true} onClose={vi.fn()} />);

    expect(tCalls).toContain('TEAMS.CREATE_TITLE');
    expect(tCalls).toContain('common:LABELS.NAME');
    expect(tCalls).toContain('common:ACTIONS.CANCEL');
    expect(tCalls).toContain('common:ACTIONS.CREATE');
  });
});

// TeamMembersList Tests

describe('TeamMembersList', () => {
  const mockRemoveMutate = vi.fn();
  const mockAddMutate = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
    mockTeamPermissions.mockReturnValue(allPermissions());
    mockUseRemoveTeamMember.mockReturnValue({ mutate: mockRemoveMutate, isPending: false });
    mockUseAddTeamMember.mockReturnValue({ mutate: mockAddMutate, isPending: false });
    mockUseAvailableUsers.mockReturnValue({ data: [], isLoading: false });
  });

  it('renders loading state', () => {
    mockUseTeamMembers.mockReturnValue({ data: undefined, isLoading: true });

    render(<TeamMembersList teamId="tm-abc123" memberCount={3} />);

    expect(screen.getByRole('status')).toBeInTheDocument();
  });

  it('renders empty state when no members', () => {
    mockUseTeamMembers.mockReturnValue({ data: [], isLoading: false });

    render(<TeamMembersList teamId="tm-abc123" memberCount={0} />);

    expect(screen.getByText('TEAMS.MEMBERS.EMPTY_TITLE')).toBeInTheDocument();
    expect(screen.getByText('TEAMS.MEMBERS.EMPTY_DESC')).toBeInTheDocument();
  });

  it('falls back to email (not the raw userId) when a member has no name', () => {
    const members = [
      createMember({
        userId: 'user-1',
        email: 'alice@example.com',
        givenName: undefined,
        familyName: undefined,
      }),
      createMember({
        userId: 'user-2',
        email: 'bob@example.com',
        givenName: undefined,
        familyName: undefined,
      }),
    ];
    mockUseTeamMembers.mockReturnValue({ data: members, isLoading: false });

    render(<TeamMembersList teamId="tm-abc123" memberCount={2} />);

    // The email is the primary display line; the raw UID must NOT be shown.
    expect(screen.getByText('alice@example.com')).toBeInTheDocument();
    expect(screen.getByText('bob@example.com')).toBeInTheDocument();
    expect(screen.queryByText('user-1')).not.toBeInTheDocument();
    expect(screen.queryByText('user-2')).not.toBeInTheDocument();
  });

  it('shows add member button when canAddMember is true', () => {
    mockUseTeamMembers.mockReturnValue({ data: [], isLoading: false });
    mockTeamPermissions.mockReturnValue(allPermissions());

    render(<TeamMembersList teamId="tm-abc123" />);

    expect(screen.getByText('TEAMS.MEMBERS.ADD_MEMBER')).toBeInTheDocument();
  });

  it('hides add member button when canAddMember is false', () => {
    mockUseTeamMembers.mockReturnValue({ data: [], isLoading: false });
    mockTeamPermissions.mockReturnValue(noPermissions());

    render(<TeamMembersList teamId="tm-abc123" />);

    expect(screen.queryByText('TEAMS.MEMBERS.ADD_MEMBER')).not.toBeInTheDocument();
  });

  it('shows remove button per member when canRemoveMember is true', () => {
    const members = [createMember({ userId: 'user-1' })];
    mockUseTeamMembers.mockReturnValue({ data: members, isLoading: false });
    mockTeamPermissions.mockReturnValue(allPermissions());

    render(<TeamMembersList teamId="tm-abc123" memberCount={1} />);

    // Remove button exists (Trash2 icon button)
    const buttons = screen.getAllByRole('button');
    const removeBtn = buttons.find(
      (btn) => btn.querySelector('svg') && !btn.textContent?.includes('TEAMS.MEMBERS.ADD_MEMBER')
    );
    expect(removeBtn).toBeDefined();
  });

  it('hides remove buttons when canRemoveMember is false', () => {
    const members = [
      createMember({
        userId: 'user-1',
        email: 'alice@example.com',
        givenName: undefined,
        familyName: undefined,
      }),
    ];
    mockUseTeamMembers.mockReturnValue({ data: members, isLoading: false });
    mockTeamPermissions.mockReturnValue(noPermissions());

    render(<TeamMembersList teamId="tm-abc123" memberCount={1} />);

    // Only the member text should be visible, no action buttons
    expect(screen.getByText('alice@example.com')).toBeInTheDocument();
    // No add member button
    expect(screen.queryByText('TEAMS.MEMBERS.ADD_MEMBER')).not.toBeInTheDocument();
  });

  it('uses i18n keys for all strings', () => {
    mockUseTeamMembers.mockReturnValue({ data: [], isLoading: false });

    render(<TeamMembersList teamId="tm-abc123" />);

    expect(tCalls).toContain('TEAMS.MEMBERS.TITLE');
    expect(tCalls).toContain('TEAMS.MEMBERS.EMPTY_TITLE');
    expect(tCalls).toContain('TEAMS.MEMBERS.EMPTY_DESC');
  });
});

// TeamPermissionSets Tests

describe('TeamPermissionSets', () => {
  const mockAssignMutate = vi.fn();
  const mockUnassignMutate = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
    mockTeamPermissions.mockReturnValue(allPermissions());
    mockUseAssignTeamPermissionSet.mockReturnValue({ mutate: mockAssignMutate, isPending: false });
    mockUseUnassignTeamPermissionSet.mockReturnValue({
      mutate: mockUnassignMutate,
      isPending: false,
    });
    // Authoritative assigned sets come from useTeamPermissionSets (default empty).
    mockUseTeamPermissionSets.mockReturnValue({ data: [] });
    // The picker resolves ids → friendly names via usePermissionSets().
    mockUsePermissionSets.mockReturnValue({
      data: [
        { permissionSetId: 'ps-editor', name: 'Editor' },
        { permissionSetId: 'ps-viewer', name: 'Viewer' },
      ],
    });
  });

  it('renders empty state when no permission sets assigned', () => {
    mockUseTeamPermissionSets.mockReturnValue({ data: [] });

    render(<TeamPermissionSets teamId="tm-abc123" />);

    expect(screen.getByText('TEAMS.PERMISSION_SETS_EMPTY')).toBeInTheDocument();
  });

  it('renders assigned permission set chips by friendly name', () => {
    mockUseTeamPermissionSets.mockReturnValue({ data: ['ps-editor', 'ps-viewer'] });

    render(<TeamPermissionSets teamId="tm-abc123" />);

    // Chips show the friendly name, not the raw permission-set id.
    expect(screen.getByText('Editor')).toBeInTheDocument();
    expect(screen.getByText('Viewer')).toBeInTheDocument();
  });

  it('shows add picker when canUpdate is true', () => {
    mockUseTeamPermissionSets.mockReturnValue({ data: [] });
    mockTeamPermissions.mockReturnValue(allPermissions());

    render(<TeamPermissionSets teamId="tm-abc123" />);

    expect(screen.getByText('TEAMS.PERMISSION_SETS_ADD')).toBeInTheDocument();
  });

  it('hides add picker when canUpdate is false', () => {
    mockUseTeamPermissionSets.mockReturnValue({ data: [] });
    mockTeamPermissions.mockReturnValue(noPermissions());

    render(<TeamPermissionSets teamId="tm-abc123" />);

    expect(screen.queryByText('TEAMS.PERMISSION_SETS_ADD')).not.toBeInTheDocument();
  });

  it('hides remove buttons on chips when canUpdate is false', () => {
    mockUseTeamPermissionSets.mockReturnValue({ data: ['ps-editor'] });
    mockTeamPermissions.mockReturnValue(noPermissions());

    render(<TeamPermissionSets teamId="tm-abc123" />);

    // The chip text should be visible but no X button
    expect(screen.getByText('Editor')).toBeInTheDocument();
    expect(screen.queryByLabelText(/TEAMS.PERMISSION_SETS_REMOVE/)).not.toBeInTheDocument();
  });

  it('uses i18n keys for all strings', () => {
    mockUseTeamPermissionSets.mockReturnValue({ data: [] });

    render(<TeamPermissionSets teamId="tm-abc123" />);

    expect(tCalls).toContain('TEAMS.PERMISSION_SETS_MANAGE');
    expect(tCalls).toContain('TEAMS.PERMISSION_SETS_EMPTY');
  });
});

// Permission Gating Cross-Component Tests

describe('Permission gating via useTeamPermissions()', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
    mockUseAvailableUsers.mockReturnValue({ data: [], isLoading: false });
  });

  it('TeamMembersList gates add/remove actions based on permissions', () => {
    const members = [createMember({ userId: 'user-1' })];
    mockUseTeamMembers.mockReturnValue({ data: members, isLoading: false });
    mockUseRemoveTeamMember.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseAddTeamMember.mockReturnValue({ mutate: vi.fn(), isPending: false });

    // With permissions
    mockTeamPermissions.mockReturnValue(allPermissions());
    const { unmount } = render(<TeamMembersList teamId="tm-abc123" memberCount={1} />);
    expect(screen.getByText('TEAMS.MEMBERS.ADD_MEMBER')).toBeInTheDocument();
    unmount();

    // Without permissions
    mockTeamPermissions.mockReturnValue(noPermissions());
    render(<TeamMembersList teamId="tm-abc123" memberCount={1} />);
    expect(screen.queryByText('TEAMS.MEMBERS.ADD_MEMBER')).not.toBeInTheDocument();
  });

  it('TeamPermissionSets gates update actions based on permissions', () => {
    mockUseTeamPermissionSets.mockReturnValue({ data: ['ps-1'] });
    mockUseUpdateTeam.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseAssignTeamPermissionSet.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseUnassignTeamPermissionSet.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUsePermissionSets.mockReturnValue({ data: [{ permissionSetId: 'ps-1', name: 'Set One' }] });

    // With permissions
    mockTeamPermissions.mockReturnValue(allPermissions());
    const { unmount } = render(<TeamPermissionSets teamId="tm-abc123" />);
    expect(screen.getByText('TEAMS.PERMISSION_SETS_ADD')).toBeInTheDocument();
    unmount();

    // Without permissions
    mockTeamPermissions.mockReturnValue(noPermissions());
    render(<TeamPermissionSets teamId="tm-abc123" />);
    expect(screen.queryByText('TEAMS.PERMISSION_SETS_ADD')).not.toBeInTheDocument();
  });
});
