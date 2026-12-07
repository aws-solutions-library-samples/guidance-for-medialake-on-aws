/**
 * UsersPage create flow: a successful create confirms itself with a toast, like
 * every other write on the page, and a refused one says why.
 *
 * The nightly users suite (users-visual.users.spec.ts) waits for "User created"
 * after the dialog closes; before this the create closed the dialog in silence.
 */

import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

const { toastSuccess, toastError, mutate } = vi.hoisted(() => ({
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
  mutate: vi.fn(),
}));

vi.mock('@/shared/components/ui/primitives', async () => {
  const actual = await vi.importActual<Record<string, unknown>>(
    '@/shared/components/ui/primitives'
  );
  return { ...actual, toast: { success: toastSuccess, error: toastError } };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/features/config', () => ({
  useActiveTenant: () => ({ data: { tenantId: 'tenant-1' } }),
}));

vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

vi.mock('@/shared/components/errors', () => ({
  FeatureErrorBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

vi.mock('../api', () => {
  const idle = () => ({ mutate: vi.fn(), isPending: false });
  return {
    useCreateUser: () => ({ mutate, isPending: false }),
    useDeleteUser: idle,
    useEnableUser: idle,
    useDisableUser: idle,
    useResetUserPassword: idle,
  };
});

// The list and the other dialogs are not under test here.
vi.mock('../components/UsersList', () => ({ UsersList: () => null }));
vi.mock('../components/DeleteUserDialog', () => ({ DeleteUserDialog: () => null }));
vi.mock('../components/UserDetailsDrawer', () => ({ UserDetailsDrawer: () => null }));
vi.mock('../components/ResetPasswordDialog', () => ({ ResetPasswordDialog: () => null }));
vi.mock('../components/CreateUserDialog', () => ({
  CreateUserDialog: ({
    isOpen,
    onSubmit,
  }: {
    isOpen: boolean;
    onSubmit: (input: Record<string, string>) => void;
  }) =>
    isOpen ? (
      <button type="button" onClick={() => onSubmit({ email: 'new@example.com' })}>
        submit-create
      </button>
    ) : null,
}));

import { UsersPage } from '../UsersPage';

function openAndSubmit() {
  render(<UsersPage />);
  fireEvent.click(screen.getByRole('button', { name: 'USERS.CREATE_USER' }));
  fireEvent.click(screen.getByRole('button', { name: 'submit-create' }));
}

describe('UsersPage create', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('confirms a successful create with a toast and closes the dialog', () => {
    mutate.mockImplementation((_input, { onSuccess }) => onSuccess());
    openAndSubmit();
    expect(toastSuccess).toHaveBeenCalledWith('USERS.USER_CREATED');
    expect(screen.queryByRole('button', { name: 'submit-create' })).toBeNull();
  });

  it('says why a refused create failed and does not claim success', () => {
    mutate.mockImplementation((_input, { onError }) => onError(new Error('taken')));
    openAndSubmit();
    expect(toastError).toHaveBeenCalled();
    expect(toastSuccess).not.toHaveBeenCalled();
  });
});
