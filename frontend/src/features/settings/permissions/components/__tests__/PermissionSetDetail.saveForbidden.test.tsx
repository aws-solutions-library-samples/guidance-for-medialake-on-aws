/**
 * PermissionSetDetail — defense-in-depth 403 handling on save.
 *
 * The UI derives edit affordances from the shared authorization mirror, but the
 * backend is the source of truth: if an edit somehow reaches the API without
 * platform authority it is denied `403 FORBIDDEN`. The detail view must
 * surface that as the clear, i18n'd `SYSTEM_SETS.EDIT_FORBIDDEN` message — never a
 * raw error, and distinct from the generic save-error and 409-conflict paths.
 *
 * We drive the REAL `handleSave` → mutation `onError` path (the mutation hook is
 * stubbed to reject with a real `ApiError`, exercising the component's own error
 * branch) and assert which toast the component chooses per status code.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { PermissionProvider } from '@/authorization';
import type { MediaLakeUser } from '@/authorization/types';
import { toast } from '@/shared/components/ui/primitives';
import { ApiError } from '@/shared/api';
import { PermissionSetDetail } from '../PermissionSetDetail';
import type { PermissionSet } from '../../types';

const TENANT = 'tenant-123';

// Mutation error is configurable per test; `mutate` invokes the caller's onError
// with it (driving the component's real error-branching in handleSave).
const { mockPs, mutationError } = vi.hoisted(() => ({
  mockPs: { current: null as PermissionSet | null },
  mutationError: { current: null as unknown },
}));

vi.mock('../../hooks/usePermissionSetHooks', () => ({
  usePermissionSet: () => ({ data: mockPs.current, isLoading: false, error: null }),
  useUpdatePermissionSet: () => ({
    mutate: (_vars: unknown, opts?: { onError?: (e: unknown) => void }) => {
      opts?.onError?.(mutationError.current);
    },
    isPending: false,
  }),
}));

// Isolate the header/save decision; child panels are covered elsewhere.
vi.mock('../PermissionMatrix', () => ({
  PermissionMatrix: ({ readOnly }: { readOnly?: boolean }) => (
    <div data-testid="matrix" data-readonly={String(!!readOnly)} />
  ),
}));
vi.mock('../TeamAssignmentPanel', () => ({ TeamAssignmentPanel: () => <div /> }));
vi.mock('../UserAssignmentPanel', () => ({ UserAssignmentPanel: () => <div /> }));
vi.mock('../EffectivePermissionsPanel', () => ({ EffectivePermissionsPanel: () => <div /> }));
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => vi.fn() }));

function makeSet(overrides: Partial<PermissionSet> = {}): PermissionSet {
  return {
    permissionSetId: 'system-viewer',
    tenantId: TENANT,
    name: 'Viewer',
    description: 'Read-only access',
    permissions: { 'assets:read': true },
    isSystem: true,
    status: 'active',
    version: 1,
    createdBy: 'system',
    updatedBy: 'system',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
    ...overrides,
  };
}

function makeUser(scopes: string[]): MediaLakeUser {
  return { userId: 'u1', tenantId: TENANT, email: 'u1@example.com', roles: [], scopes };
}

function apiError(status: number): ApiError {
  return ApiError.fromStatus(status);
}

/** Render as a platform admin (editable) and dirty the name so Save is enabled. */
async function renderEditableAndDirty(ps: PermissionSet) {
  mockPs.current = ps;
  const user = userEvent.setup();
  render(
    <PermissionProvider user={makeUser(['*:*', 'platform.*:*'])}>
      <PermissionSetDetail permissionSetId={ps.permissionSetId} />
    </PermissionProvider>
  );
  const nameInput = screen.getByRole('textbox', { name: 'Name' });
  await user.type(nameInput, ' Edited');
  const saveBtn = await screen.findByRole('button', { name: /save/i });
  await user.click(saveBtn);
  return user;
}

describe('PermissionSetDetail — 403 save handling (defense-in-depth)', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    mutationError.current = null;
  });

  it('surfaces the platform-authority message when the backend denies with 403', async () => {
    const errorSpy = vi.spyOn(toast, 'error');
    mutationError.current = apiError(403);

    await renderEditableAndDirty(makeSet());

    expect(errorSpy).toHaveBeenCalledWith(
      'Editing a system permission set requires platform authority.'
    );
  });

  it('does NOT show the platform-authority message for a generic 500 error', async () => {
    const errorSpy = vi.spyOn(toast, 'error');
    mutationError.current = apiError(500);

    await renderEditableAndDirty(makeSet());

    // A generic failure uses the ordinary save-error copy, not the 403 message.
    expect(errorSpy).toHaveBeenCalled();
    expect(errorSpy).not.toHaveBeenCalledWith(
      'Editing a system permission set requires platform authority.'
    );
  });

  it('does not route a 409 conflict to the forbidden toast', async () => {
    const errorSpy = vi.spyOn(toast, 'error');
    mutationError.current = apiError(409);

    await renderEditableAndDirty(makeSet());

    // 409 opens the conflict dialog; it must not be mistaken for a 403.
    expect(errorSpy).not.toHaveBeenCalledWith(
      'Editing a system permission set requires platform authority.'
    );
  });
});
