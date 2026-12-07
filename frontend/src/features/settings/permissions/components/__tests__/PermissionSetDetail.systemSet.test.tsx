/**
 * PermissionSetDetail — system-set editability by platform authority.
 *
 * A system/platform set is read-only for a tenant actor but EDITABLE for a
 * platform-authority holder. Platform authority is derived through the REAL
 * shared authorization mirror — we wrap the component in a real
 * `PermissionProvider` and assert the actual rendered affordances, NOT a mocked
 * boolean (2.8 discipline: consume the mirror, never a stub). Two personas:
 *
 *   - tenant `*:*` (super-admin, NO platform authority) → read-only heading +
 *     System badge; the carve-out means `*:*` does NOT unlock editing;
 *   - platform admin (`*:*` + `platform.*:*`) → editable name Input (controls
 *     enabled) with the System badge still visible.
 *
 * A custom (non-system) set stays editable regardless (no regression).
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { PermissionProvider } from '@/authorization';
import type { MediaLakeUser } from '@/authorization/types';
import { PermissionSetDetail } from '../PermissionSetDetail';
import type { PermissionSet } from '../../types';

const TENANT = 'tenant-123';

const { mockPs } = vi.hoisted(() => ({ mockPs: { current: null as PermissionSet | null } }));

vi.mock('../../hooks/usePermissionSetHooks', () => ({
  usePermissionSet: () => ({ data: mockPs.current, isLoading: false, error: null }),
  useUpdatePermissionSet: () => ({ mutate: vi.fn(), isPending: false }),
}));

// Child panels/matrix are exercised in their own suites; stub them so this test
// isolates the read-only vs. editable header decision driven by the mirror.
vi.mock('../PermissionMatrix', () => ({
  PermissionMatrix: ({ readOnly }: { readOnly?: boolean }) => (
    <div data-testid="matrix" data-readonly={String(!!readOnly)} />
  ),
}));
vi.mock('../TeamAssignmentPanel', () => ({ TeamAssignmentPanel: () => <div /> }));
vi.mock('../UserAssignmentPanel', () => ({ UserAssignmentPanel: () => <div /> }));
vi.mock('../EffectivePermissionsPanel', () => ({ EffectivePermissionsPanel: () => <div /> }));
vi.mock('../ContextualActionBar', () => ({ ContextualActionBar: () => <div /> }));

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
  return {
    userId: 'u1',
    tenantId: TENANT,
    email: 'u1@example.com',
    roles: [],
    scopes,
  };
}

function renderWith(scopes: string[], ps: PermissionSet, children?: ReactNode) {
  mockPs.current = ps;
  return render(
    <PermissionProvider user={makeUser(scopes)}>
      <PermissionSetDetail permissionSetId={ps.permissionSetId} />
      {children}
    </PermissionProvider>
  );
}

describe('PermissionSetDetail — system-set editability', () => {
  it('tenant *:* (no platform authority) sees a READ-ONLY system set + badge', () => {
    renderWith(['*:*'], makeSet());

    // Name rendered as a heading, NOT an editable textbox — the carve-out means
    // a tenant super-admin cannot edit a system set.
    expect(screen.getByRole('heading', { name: 'Viewer' })).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: 'Name' })).toBeNull();
    // The System badge and read-only warning are present.
    expect(screen.getByText('System')).toBeInTheDocument();
    expect(
      screen.getByText('This is a system-managed permission set and cannot be modified.')
    ).toBeInTheDocument();
    // The matrix is read-only.
    expect(screen.getByTestId('matrix').getAttribute('data-readonly')).toBe('true');
  });

  it('platform admin (*:* + platform.*:*) can EDIT a system set; badge stays visible', () => {
    renderWith(['*:*', 'platform.*:*'], makeSet());

    // Name is now an editable textbox (controls enabled) — platform authority
    // unlocks editing via the shared mirror.
    expect(screen.getByRole('textbox', { name: 'Name' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Viewer' })).toBeNull();
    // Badge remains as an informational marker; the platform-edit notice shows.
    expect(screen.getByText('System')).toBeInTheDocument();
    expect(screen.getByText(/editing it with platform authority/i)).toBeInTheDocument();
    // The matrix is editable.
    expect(screen.getByTestId('matrix').getAttribute('data-readonly')).toBe('false');
  });

  it('a custom (non-system) set stays editable for a tenant editor (no regression)', () => {
    renderWith(
      ['permissions:update'],
      makeSet({ permissionSetId: 'ps-custom', name: 'My Set', isSystem: false })
    );

    expect(screen.getByRole('textbox', { name: 'Name' })).toBeInTheDocument();
    // No System badge for a custom set.
    expect(screen.queryByText('System')).toBeNull();
    expect(screen.getByTestId('matrix').getAttribute('data-readonly')).toBe('false');
  });

  it('an archived system set is read-only even for a platform admin', () => {
    renderWith(['*:*', 'platform.*:*'], makeSet({ status: 'archived' }));

    // Archived → read-only regardless of platform authority.
    expect(screen.getByRole('heading', { name: 'Viewer' })).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: 'Name' })).toBeNull();
  });
});
