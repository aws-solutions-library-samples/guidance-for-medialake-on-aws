import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { PermissionSetList } from '../PermissionSetList';
import type { PermissionSet } from '../../types';

// PermissionSetList fetches internally — mock the data hooks rather than passing props.
const mockNavigate = vi.fn();
const mockDeleteMutate = vi.fn();
const mockRestoreMutate = vi.fn();
const mockCreateMutate = vi.fn();
let mockSets: PermissionSet[] = [];
let mockCanManage = true;

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => mockNavigate,
}));

// Render gated children unconditionally; control manage-permission via mockCanManage.
vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  usePermission: () => ({ can: () => mockCanManage }),
}));

vi.mock('../../hooks/usePermissionSetHooks', () => ({
  usePermissionSets: () => ({ data: mockSets, isLoading: false }),
  useDeletePermissionSet: () => ({ mutate: mockDeleteMutate, isPending: false }),
  useRestorePermissionSet: () => ({ mutate: mockRestoreMutate, isPending: false }),
  useCreatePermissionSet: () => ({ mutate: mockCreateMutate, isPending: false }),
}));

function makeSet(overrides: Partial<PermissionSet> = {}): PermissionSet {
  return {
    permissionSetId: 'p1',
    tenantId: 't1',
    name: 'Editors',
    description: 'Can edit',
    permissions: {},
    status: 'active',
    version: 1,
    createdBy: 'u1',
    updatedBy: 'u1',
    createdAt: '2026-06-01',
    updatedAt: '2026-06-01',
    ...overrides,
  };
}

describe('PermissionSetList (data-grid)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockSets = [makeSet()];
    mockCanManage = true;
  });

  it('renders rows and exposes a kebab actions menu with Delete', async () => {
    const user = userEvent.setup();
    render(<PermissionSetList />);

    expect(screen.getByText('Editors')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /actions/i }));
    expect(screen.getByRole('menuitem', { name: /delete/i })).toBeInTheDocument();
  });

  it('navigates to the detail route on row click', async () => {
    const user = userEvent.setup();
    render(<PermissionSetList />);

    await user.click(screen.getByText('Editors'));
    expect(mockNavigate).toHaveBeenCalledWith({
      to: '/settings/permissions/$permissionSetId',
      params: { permissionSetId: 'p1' },
    });
  });

  it('filters rows via the global search box', async () => {
    const user = userEvent.setup();
    mockSets = [makeSet(), makeSet({ permissionSetId: 'p2', name: 'Viewers' })];
    render(<PermissionSetList />);

    expect(screen.getByText('Editors')).toBeInTheDocument();
    expect(screen.getByText('Viewers')).toBeInTheDocument();

    await user.type(screen.getByRole('searchbox'), 'View');
    expect(screen.queryByText('Editors')).toBeNull();
    expect(screen.getByText('Viewers')).toBeInTheDocument();
  });

  it('hides Archive/Restore/Delete for system sets (Copy only)', async () => {
    const user = userEvent.setup();
    mockSets = [makeSet({ permissionSetId: 'system-editor', name: 'System Editor' })];
    render(<PermissionSetList />);

    await user.click(screen.getByRole('button', { name: /actions/i }));
    const menu = screen.getByRole('menu');
    expect(within(menu).getByRole('menuitem', { name: /copy/i })).toBeInTheDocument();
    expect(within(menu).queryByRole('menuitem', { name: /archive/i })).toBeNull();
    expect(within(menu).queryByRole('menuitem', { name: /restore/i })).toBeNull();
    expect(within(menu).queryByRole('menuitem', { name: /delete/i })).toBeNull();
  });

  it('hides the row-actions menu when the user lacks manage permission', async () => {
    mockCanManage = false;
    render(<PermissionSetList />);
    expect(screen.getByText('Editors')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /actions/i })).toBeNull();
  });
});
