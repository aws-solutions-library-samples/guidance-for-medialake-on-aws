/**
 * Teams Dialogs & Detail — Component Tests
 *
 * Tests EditTeamDialog, DeleteTeamDialog, AddMemberDialog, TeamDetail
 * for rendering, permission gating, form validation, and i18n usage.
 *
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

// Mocks

const mockUseTeam = vi.fn();
const mockUseCreateTeam = vi.fn();
const mockUseUpdateTeam = vi.fn();
const mockUseDeleteTeam = vi.fn();
const mockUseTeamMembers = vi.fn();
const mockUseAddTeamMember = vi.fn();
const mockUseRemoveTeamMember = vi.fn();
const mockUseAvailableUsers = vi.fn();
const mockUseAssignTeamPermissionSet = vi.fn();
const mockUseUnassignTeamPermissionSet = vi.fn();
const mockUseTeamPermissionSets = vi.fn();
const mockUseTeamAdmins = vi.fn();
const mockUseGrantTeamAdmin = vi.fn();
const mockUseRevokeTeamAdmin = vi.fn();

vi.mock('../api', () => ({
  useTeam: (...args: unknown[]) => mockUseTeam(...args),
  useCreateTeam: () => mockUseCreateTeam(),
  useUpdateTeam: () => mockUseUpdateTeam(),
  useDeleteTeam: () => mockUseDeleteTeam(),
  useTeamMembers: (...args: unknown[]) => mockUseTeamMembers(...args),
  useAddTeamMember: (...args: unknown[]) => mockUseAddTeamMember(...args),
  useRemoveTeamMember: (...args: unknown[]) => mockUseRemoveTeamMember(...args),
  useAvailableUsers: () => mockUseAvailableUsers(),
  useAssignTeamPermissionSet: (...args: unknown[]) => mockUseAssignTeamPermissionSet(...args),
  useUnassignTeamPermissionSet: (...args: unknown[]) => mockUseUnassignTeamPermissionSet(...args),
  useTeamPermissionSets: (...args: unknown[]) => mockUseTeamPermissionSets(...args),
  useTeamAdmins: (...args: unknown[]) => mockUseTeamAdmins(...args),
  useGrantTeamAdmin: (...args: unknown[]) => mockUseGrantTeamAdmin(...args),
  useRevokeTeamAdmin: (...args: unknown[]) => mockUseRevokeTeamAdmin(...args),
}));

// TeamDetail embeds TeamPermissionSets, which resolves permission-set names via
// this hook — mock it so the component renders without a QueryClient provider.
const mockUsePermissionSets = vi.fn();

vi.mock('@/features/settings/permissions/hooks', () => ({
  usePermissionSets: () => mockUsePermissionSets(),
}));

const mockTeamPermissions = vi.fn();

vi.mock('@/authorization', () => ({
  useTeamPermissions: () => mockTeamPermissions(),
}));
// The team agent tools have their own tests (features/agents/__tests__/management.test.tsx).
vi.mock('@/features/agents/management/ManagementPages', () => ({
  TeamAgentToolsSection: () => null,
}));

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

import { EditTeamDialog } from '../components/EditTeamDialog';
import { DeleteTeamDialog } from '../components/DeleteTeamDialog';
import { AddMemberDialog } from '../components/AddMemberDialog';
import { TeamDetail } from '../components/TeamDetail';
import type { Team } from '../types';

// Fixtures

function createTeam(overrides: Partial<Team> = {}): Team {
  return {
    teamId: 'tm-abc123',
    tenantId: 't-test',
    name: 'Engineering',
    description: 'Engineering team',
    department: 'Tech',
    visibility: 'public',
    assignedPermissionSets: ['ps-editor'],
    memberCount: 3,
    status: 'active',
    createdAt: '2025-06-01T00:00:00Z',
    createdBy: 'user-1',
    updatedAt: '2025-06-01T00:00:00Z',
    updatedBy: 'user-1',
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

// EditTeamDialog Tests

describe('EditTeamDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
    mockUseUpdateTeam.mockReturnValue({ mutate: vi.fn(), isPending: false });
    // The permission-set picker resolves friendly names via usePermissionSets().
    mockUsePermissionSets.mockReturnValue({ data: [] });
  });

  it('renders form fields when open and user has canUpdate', () => {
    mockTeamPermissions.mockReturnValue(allPermissions());

    render(<EditTeamDialog isOpen={true} onClose={vi.fn()} team={createTeam()} />);

    expect(screen.getByText('TEAMS.EDIT_TITLE')).toBeInTheDocument();
    expect(screen.getByText('common:LABELS.NAME')).toBeInTheDocument();
    expect(screen.getByText('common:LABELS.DESCRIPTION')).toBeInTheDocument();
    expect(screen.getByText('common:LABELS.DEPARTMENT')).toBeInTheDocument();
    expect(screen.getByText('TEAMS.VISIBILITY_LABEL')).toBeInTheDocument();
  });

  it('returns null when user lacks canUpdate permission', () => {
    mockTeamPermissions.mockReturnValue(noPermissions());

    const { container } = render(
      <EditTeamDialog isOpen={true} onClose={vi.fn()} team={createTeam()} />
    );

    expect(container.innerHTML).toBe('');
  });

  it('pre-fills form with team data', () => {
    mockTeamPermissions.mockReturnValue(allPermissions());
    const team = createTeam({ name: 'Design', description: 'Design team' });

    render(<EditTeamDialog isOpen={true} onClose={vi.fn()} team={team} />);

    expect(screen.getByDisplayValue('Design')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Design team')).toBeInTheDocument();
  });

  it('uses i18n keys for all form labels and buttons', () => {
    mockTeamPermissions.mockReturnValue(allPermissions());

    render(<EditTeamDialog isOpen={true} onClose={vi.fn()} team={createTeam()} />);

    expect(tCalls).toContain('TEAMS.EDIT_TITLE');
    expect(tCalls).toContain('common:LABELS.NAME');
    expect(tCalls).toContain('common:ACTIONS.CANCEL');
    expect(tCalls).toContain('common:ACTIONS.SAVE');
  });
});

// DeleteTeamDialog Tests

describe('DeleteTeamDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
    mockUseDeleteTeam.mockReturnValue({ mutate: vi.fn(), isPending: false });
  });

  it('renders confirmation dialog when open and user has canDelete', () => {
    mockTeamPermissions.mockReturnValue(allPermissions());

    render(<DeleteTeamDialog isOpen={true} onClose={vi.fn()} team={createTeam()} />);

    expect(screen.getByText('TEAMS.DELETE_TITLE')).toBeInTheDocument();
    expect(screen.getByText('TEAMS.DELETE_CONFIRM')).toBeInTheDocument();
    expect(screen.getByText('Engineering')).toBeInTheDocument();
  });

  it('returns null when user lacks canDelete permission', () => {
    mockTeamPermissions.mockReturnValue(noPermissions());

    const { container } = render(
      <DeleteTeamDialog isOpen={true} onClose={vi.fn()} team={createTeam()} />
    );

    expect(container.innerHTML).toBe('');
  });

  it('shows team name in confirmation', () => {
    mockTeamPermissions.mockReturnValue(allPermissions());
    const team = createTeam({ name: 'Marketing' });

    render(<DeleteTeamDialog isOpen={true} onClose={vi.fn()} team={team} />);

    expect(screen.getByText('Marketing')).toBeInTheDocument();
  });

  it('uses i18n keys for all strings', () => {
    mockTeamPermissions.mockReturnValue(allPermissions());

    render(<DeleteTeamDialog isOpen={true} onClose={vi.fn()} team={createTeam()} />);

    expect(tCalls).toContain('TEAMS.DELETE_TITLE');
    expect(tCalls).toContain('TEAMS.DELETE_CONFIRM');
    expect(tCalls).toContain('common:ACTIONS.CANCEL');
    expect(tCalls).toContain('TEAMS.DELETE_TEAM');
  });
});

// AddMemberDialog Tests

describe('AddMemberDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
    mockUseAddTeamMember.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseTeamMembers.mockReturnValue({ data: [], isLoading: false });
  });

  it('renders dialog with user select when open', () => {
    mockUseAvailableUsers.mockReturnValue({
      data: [
        { userId: 'u-1', email: 'alice@example.com', givenName: 'Alice', familyName: 'Smith' },
      ],
      isLoading: false,
    });

    render(<AddMemberDialog teamId="tm-abc123" isOpen={true} onClose={vi.fn()} />);

    expect(screen.getByText('TEAMS.ADD_MEMBER_TITLE')).toBeInTheDocument();
    expect(screen.getByText('TEAMS.SELECT_USER_LABEL')).toBeInTheDocument();
  });

  it('shows loading spinner while users are loading', () => {
    mockUseAvailableUsers.mockReturnValue({ data: undefined, isLoading: true });

    render(<AddMemberDialog teamId="tm-abc123" isOpen={true} onClose={vi.fn()} />);

    expect(screen.getByRole('status')).toBeInTheDocument();
  });

  it('disables add button when no user is selected', () => {
    mockUseAvailableUsers.mockReturnValue({ data: [], isLoading: false });

    render(<AddMemberDialog teamId="tm-abc123" isOpen={true} onClose={vi.fn()} />);

    const addBtn = screen.getByText('common:ACTIONS.ADD');
    expect(addBtn.closest('button')).toBeDisabled();
  });

  it('uses i18n keys for all strings', () => {
    mockUseAvailableUsers.mockReturnValue({ data: [], isLoading: false });

    render(<AddMemberDialog teamId="tm-abc123" isOpen={true} onClose={vi.fn()} />);

    expect(tCalls).toContain('TEAMS.ADD_MEMBER_TITLE');
    expect(tCalls).toContain('common:ACTIONS.CANCEL');
    expect(tCalls).toContain('common:ACTIONS.ADD');
  });
});

// TeamDetail Tests

describe('TeamDetail', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
    mockTeamPermissions.mockReturnValue(allPermissions());
    mockUseTeamMembers.mockReturnValue({ data: [], isLoading: false });
    mockUseRemoveTeamMember.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseAddTeamMember.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseAvailableUsers.mockReturnValue({ data: [], isLoading: false });
    mockUseUpdateTeam.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseAssignTeamPermissionSet.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseUnassignTeamPermissionSet.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUsePermissionSets.mockReturnValue({ data: [] });
    mockUseTeamPermissionSets.mockReturnValue({ data: [] });
    mockUseTeamAdmins.mockReturnValue({ data: [] });
    mockUseGrantTeamAdmin.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseRevokeTeamAdmin.mockReturnValue({ mutate: vi.fn(), isPending: false });
  });

  it('renders loading state', () => {
    mockUseTeam.mockReturnValue({ data: undefined, isLoading: true, error: null });

    render(<TeamDetail teamId="tm-abc123" />);

    expect(screen.getByRole('status')).toBeInTheDocument();
  });

  it('renders error state with back button', () => {
    mockUseTeam.mockReturnValue({
      data: undefined,
      isLoading: false,
      error: new Error('Not found'),
    });
    const onBack = vi.fn();

    render(<TeamDetail teamId="tm-abc123" onBack={onBack} />);

    expect(screen.getByText('common:ERRORS.LOAD_FAILED')).toBeInTheDocument();
    expect(screen.getByText('common:ACTIONS.BACK')).toBeInTheDocument();
  });

  it('renders team detail with metadata', () => {
    const team = createTeam({ name: 'Engineering', memberCount: 5 });
    mockUseTeam.mockReturnValue({ data: team, isLoading: false, error: null });

    render(<TeamDetail teamId="tm-abc123" />);

    expect(screen.getByText('Engineering')).toBeInTheDocument();
    expect(screen.getByText('TEAMS.VISIBILITY.PUBLIC')).toBeInTheDocument();
    expect(screen.getByText('TEAMS.COLUMNS.MEMBERS')).toBeInTheDocument();
  });

  it('shows edit/delete buttons when user has permissions', () => {
    const team = createTeam();
    mockUseTeam.mockReturnValue({ data: team, isLoading: false, error: null });
    mockTeamPermissions.mockReturnValue(allPermissions());

    render(<TeamDetail teamId="tm-abc123" onEdit={vi.fn()} onDelete={vi.fn()} />);

    expect(screen.getByText('TEAMS.EDIT_TEAM')).toBeInTheDocument();
    expect(screen.getByText('TEAMS.DELETE_TEAM')).toBeInTheDocument();
  });

  it('hides edit/delete buttons when user lacks permissions', () => {
    const team = createTeam();
    mockUseTeam.mockReturnValue({ data: team, isLoading: false, error: null });
    mockTeamPermissions.mockReturnValue(noPermissions());

    render(<TeamDetail teamId="tm-abc123" onEdit={vi.fn()} onDelete={vi.fn()} />);

    expect(screen.queryByText('TEAMS.EDIT_TEAM')).not.toBeInTheDocument();
    expect(screen.queryByText('TEAMS.DELETE_TEAM')).not.toBeInTheDocument();
  });

  it('hides delete button for already-deleted teams', () => {
    const team = createTeam({ status: 'deleted' });
    mockUseTeam.mockReturnValue({ data: team, isLoading: false, error: null });
    mockTeamPermissions.mockReturnValue(allPermissions());

    render(<TeamDetail teamId="tm-abc123" onEdit={vi.fn()} onDelete={vi.fn()} />);

    expect(screen.queryByText('TEAMS.DELETE_TEAM')).not.toBeInTheDocument();
  });

  it('uses i18n keys for metadata labels', () => {
    const team = createTeam({ department: 'Engineering' });
    mockUseTeam.mockReturnValue({ data: team, isLoading: false, error: null });

    render(<TeamDetail teamId="tm-abc123" />);

    expect(tCalls).toContain('TEAMS.COLUMNS.VISIBILITY');
    expect(tCalls).toContain('TEAMS.COLUMNS.MEMBERS');
    expect(tCalls).toContain('TEAMS.COLUMNS.CREATED');
    expect(tCalls).toContain('common:LABELS.DEPARTMENT');
  });
});
