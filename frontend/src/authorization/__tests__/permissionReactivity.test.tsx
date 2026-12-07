/**
 * Permission Reactivity — Integration Tests
 *
 * Tests that the full permission pipeline reacts correctly to auth state
 * transitions: login → ability builds → gates open, logout → ability clears
 * → all gates close, and token refresh / role change → ability re-evaluates.
 *
 * Uses PermissionBridge with a consumer component that displays permission
 * state, mocking the auth store hooks to simulate transitions.
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { PermissionBridge } from '../components/PermissionBridge';
import { usePermission } from '../hooks/usePermission';
import { PERSONA_SCOPES } from './fixtures';
import type { Role } from '../constants';
import type { AuthUser } from '@/features/auth/types';
import type { AuthSessionStatus } from '@/features/auth/types';

// Mocks

const mockUseAuthUser = vi.fn<() => AuthUser | null>();
const mockUseAuthStatus = vi.fn<() => AuthSessionStatus>();

vi.mock('@/features/auth/store/authStore', () => ({
  useAuthUser: () => mockUseAuthUser(),
  useAuthStatus: () => mockUseAuthStatus(),
}));

vi.mock('@/utils/logger');

// Test consumer — renders permission state as data-testid spans

function PermissionConsumer() {
  const { can, isAuthenticated } = usePermission();
  return (
    <div>
      <span data-testid="authenticated">{String(isAuthenticated)}</span>
      <span data-testid="can-read-asset">{String(can('read', 'Asset'))}</span>
      <span data-testid="can-create-asset">{String(can('create', 'Asset'))}</span>
      <span data-testid="can-manage-tenant">{String(can('manage', 'Tenant'))}</span>
      <span data-testid="can-read-setting">{String(can('read', 'Setting'))}</span>
    </div>
  );
}

// Helpers

function createAuthUser(overrides: Partial<AuthUser> = {}): AuthUser {
  const { customClaims: overrideClaims, roles: overrideRoles, ...rest } = overrides;
  const roles = overrideRoles ?? ['viewer'];
  const scopes = (PERSONA_SCOPES[roles[0] as Role] ?? []).join(',');
  return {
    id: 'user-1',
    email: 'test@example.com',
    tenantId: 'tenant-123',
    name: 'Test User',
    teams: [],
    ...rest,
    roles,
    customClaims: {
      'custom:tenant_id': 'tenant-123',
      'custom:permissions': scopes,
      ...overrideClaims,
    },
  };
}

function renderBridge() {
  return render(
    <PermissionBridge>
      <PermissionConsumer />
    </PermissionBridge>
  );
}

// Tests

describe('Permission Reactivity', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  /**
   * WHEN useAuthUser() returns a new value, THE
   * PermissionBridge SHALL trigger a re-mapping and the PermissionProvider
   * SHALL update the ability.
   *
   * Scenario: Start UNAUTHENTICATED (null user) → transition to
   * AUTHENTICATED with viewer role → verify gates open for viewer.
   */
  describe('Login flow (UNAUTHENTICATED → AUTHENTICATED)', () => {
    it('opens correct gates when user logs in with viewer role', () => {
      // Start unauthenticated
      mockUseAuthUser.mockReturnValue(null);
      mockUseAuthStatus.mockReturnValue('UNAUTHENTICATED');

      const { rerender } = renderBridge();

      // All gates closed
      expect(screen.getByTestId('authenticated')).toHaveTextContent('false');
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('false');
      expect(screen.getByTestId('can-create-asset')).toHaveTextContent('false');
      expect(screen.getByTestId('can-manage-tenant')).toHaveTextContent('false');
      expect(screen.getByTestId('can-read-setting')).toHaveTextContent('false');

      // Transition to authenticated viewer
      mockUseAuthUser.mockReturnValue(createAuthUser({ roles: ['viewer'] }));
      mockUseAuthStatus.mockReturnValue('AUTHENTICATED');

      rerender(
        <PermissionBridge>
          <PermissionConsumer />
        </PermissionBridge>
      );

      // Viewer gates open
      expect(screen.getByTestId('authenticated')).toHaveTextContent('true');
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('true');
      // Viewer cannot create assets
      expect(screen.getByTestId('can-create-asset')).toHaveTextContent('false');
      // Viewer cannot manage tenants
      expect(screen.getByTestId('can-manage-tenant')).toHaveTextContent('false');
    });

    it('opens admin gates when user logs in with admin role', () => {
      mockUseAuthUser.mockReturnValue(null);
      mockUseAuthStatus.mockReturnValue('UNAUTHENTICATED');

      const { rerender } = renderBridge();

      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('false');

      // Transition to authenticated admin
      mockUseAuthUser.mockReturnValue(createAuthUser({ roles: ['admin'] }));
      mockUseAuthStatus.mockReturnValue('AUTHENTICATED');

      rerender(
        <PermissionBridge>
          <PermissionConsumer />
        </PermissionBridge>
      );

      expect(screen.getByTestId('authenticated')).toHaveTextContent('true');
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('true');
      expect(screen.getByTestId('can-create-asset')).toHaveTextContent('true');
      expect(screen.getByTestId('can-read-setting')).toHaveTextContent('true');
    });
  });

  /**
   * WHEN a user logs out, THE ability SHALL be cleared
   * to an empty state and all permission gates SHALL close.
   *
   * WHEN a token expires mid-session, THE auth store
   * reset SHALL cascade through the PermissionBridge to produce a null
   * user and empty ability, closing all permission gates.
   *
   * Scenario: Start AUTHENTICATED (admin) → transition to UNAUTHENTICATED
   * → verify all gates close.
   */
  describe('Logout flow (AUTHENTICATED → UNAUTHENTICATED)', () => {
    it('closes all gates when admin user logs out', () => {
      // Start as admin
      mockUseAuthUser.mockReturnValue(createAuthUser({ roles: ['admin'] }));
      mockUseAuthStatus.mockReturnValue('AUTHENTICATED');

      const { rerender } = renderBridge();

      // Admin gates open
      expect(screen.getByTestId('authenticated')).toHaveTextContent('true');
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('true');
      expect(screen.getByTestId('can-create-asset')).toHaveTextContent('true');
      expect(screen.getByTestId('can-read-setting')).toHaveTextContent('true');

      // Logout
      mockUseAuthUser.mockReturnValue(null);
      mockUseAuthStatus.mockReturnValue('UNAUTHENTICATED');

      rerender(
        <PermissionBridge>
          <PermissionConsumer />
        </PermissionBridge>
      );

      // All gates closed
      expect(screen.getByTestId('authenticated')).toHaveTextContent('false');
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('false');
      expect(screen.getByTestId('can-create-asset')).toHaveTextContent('false');
      expect(screen.getByTestId('can-manage-tenant')).toHaveTextContent('false');
      expect(screen.getByTestId('can-read-setting')).toHaveTextContent('false');
    });

    it('closes all gates when token expires (simulated session reset)', () => {
      // Start as publisher
      mockUseAuthUser.mockReturnValue(createAuthUser({ roles: ['publisher'] }));
      mockUseAuthStatus.mockReturnValue('AUTHENTICATED');

      const { rerender } = renderBridge();

      expect(screen.getByTestId('authenticated')).toHaveTextContent('true');
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('true');

      // Token expires → auth store resets to null user
      mockUseAuthUser.mockReturnValue(null);
      mockUseAuthStatus.mockReturnValue('UNAUTHENTICATED');

      rerender(
        <PermissionBridge>
          <PermissionConsumer />
        </PermissionBridge>
      );

      expect(screen.getByTestId('authenticated')).toHaveTextContent('false');
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('false');
      expect(screen.getByTestId('can-create-asset')).toHaveTextContent('false');
    });
  });

  /**
   * WHEN useAuthUser() returns a new value, THE
   * PermissionBridge SHALL trigger a re-mapping and ALL PermissionGate and
   * usePermission consumers SHALL re-evaluate their permission checks.
   *
   * Scenario: Start AUTHENTICATED (viewer) → update user to admin role →
   * verify gates re-evaluate and new permissions are available.
   */
  describe('Token refresh / role change (viewer → admin)', () => {
    it('re-evaluates gates when user role changes from viewer to admin', () => {
      // Start as viewer
      mockUseAuthUser.mockReturnValue(createAuthUser({ roles: ['viewer'] }));
      mockUseAuthStatus.mockReturnValue('AUTHENTICATED');

      const { rerender } = renderBridge();

      // Viewer permissions
      expect(screen.getByTestId('authenticated')).toHaveTextContent('true');
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('true');
      expect(screen.getByTestId('can-create-asset')).toHaveTextContent('false');
      expect(screen.getByTestId('can-manage-tenant')).toHaveTextContent('false');

      // Token refresh brings admin role
      mockUseAuthUser.mockReturnValue(createAuthUser({ roles: ['admin'] }));
      mockUseAuthStatus.mockReturnValue('AUTHENTICATED');

      rerender(
        <PermissionBridge>
          <PermissionConsumer />
        </PermissionBridge>
      );

      // Admin permissions now available
      expect(screen.getByTestId('authenticated')).toHaveTextContent('true');
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('true');
      expect(screen.getByTestId('can-create-asset')).toHaveTextContent('true');
      expect(screen.getByTestId('can-read-setting')).toHaveTextContent('true');
    });

    it('re-evaluates gates when user role changes from viewer to platform_admin', () => {
      mockUseAuthUser.mockReturnValue(createAuthUser({ roles: ['viewer'] }));
      mockUseAuthStatus.mockReturnValue('AUTHENTICATED');

      const { rerender } = renderBridge();

      expect(screen.getByTestId('can-manage-tenant')).toHaveTextContent('false');

      // Token refresh brings platform_admin role
      mockUseAuthUser.mockReturnValue(createAuthUser({ roles: ['platform_admin'] }));
      mockUseAuthStatus.mockReturnValue('AUTHENTICATED');

      rerender(
        <PermissionBridge>
          <PermissionConsumer />
        </PermissionBridge>
      );

      expect(screen.getByTestId('can-manage-tenant')).toHaveTextContent('true');
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('true');
      expect(screen.getByTestId('can-create-asset')).toHaveTextContent('true');
    });

    it('restricts gates when user role downgrades from admin to viewer', () => {
      // Start as admin
      mockUseAuthUser.mockReturnValue(createAuthUser({ roles: ['admin'] }));
      mockUseAuthStatus.mockReturnValue('AUTHENTICATED');

      const { rerender } = renderBridge();

      expect(screen.getByTestId('can-create-asset')).toHaveTextContent('true');

      // Role downgrade to viewer
      mockUseAuthUser.mockReturnValue(createAuthUser({ roles: ['viewer'] }));
      mockUseAuthStatus.mockReturnValue('AUTHENTICATED');

      rerender(
        <PermissionBridge>
          <PermissionConsumer />
        </PermissionBridge>
      );

      expect(screen.getByTestId('authenticated')).toHaveTextContent('true');
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('true');
      expect(screen.getByTestId('can-create-asset')).toHaveTextContent('false');
    });
  });
});
