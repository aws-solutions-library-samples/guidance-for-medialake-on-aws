/**
 * PermissionBridge — Unit Tests
 *
 * Tests that PermissionBridge correctly bridges the Zustand auth store
 * to the CASL PermissionProvider by verifying user mapping, loading state,
 * and ability context for each auth status.
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { PermissionBridge } from '../components/PermissionBridge';
import { usePermission } from '../hooks/usePermission';
import { PERSONA_SCOPES } from './fixtures';
import type { Role } from '../constants';
import type { AuthUser } from '@/features/auth/types';
import type { AuthSessionStatus } from '@/features/auth/types';

// Mock auth store hooks
const mockUseAuthUser = vi.fn<() => AuthUser | null>();
const mockUseAuthStatus = vi.fn<() => AuthSessionStatus>();

vi.mock('@/features/auth/store/authStore', () => ({
  useAuthUser: () => mockUseAuthUser(),
  useAuthStatus: () => mockUseAuthStatus(),
}));

// Mock logger to suppress warnings during tests
vi.mock('@/utils/logger');

/**
 * Test consumer component that reads permission state from context
 * and renders it as testable DOM elements.
 */
function PermissionConsumer() {
  const { can, cannot, isAuthenticated } = usePermission();

  return (
    <div>
      <span data-testid="authenticated">{String(isAuthenticated)}</span>
      <span data-testid="can-read-asset">{String(can('read', 'Asset'))}</span>
      <span data-testid="can-create-asset">{String(can('create', 'Asset'))}</span>
      <span data-testid="can-manage-tenant">{String(can('manage', 'Tenant'))}</span>
      <span data-testid="cannot-read-asset">{String(cannot('read', 'Asset'))}</span>
    </div>
  );
}

/**
 * Creates a valid AuthUser fixture for testing.
 *
 * Authorization is scope-driven: the mapper ignores `roles` and reads scopes
 * from `customClaims['custom:permissions']`. To keep these persona-oriented
 * tests readable, we accept a role and inject the matching scope bundle.
 */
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

describe('PermissionBridge', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  /**
   * WHILE auth status is LOADING, pass loading=true
   * to PermissionProvider.
   *
   * When loading, PermissionProvider renders its loadingFallback (null by default),
   * so the consumer should not be rendered.
   */
  describe('LOADING status', () => {
    it('renders loading state and does not expose children', () => {
      mockUseAuthUser.mockReturnValue(null);
      mockUseAuthStatus.mockReturnValue('LOADING');

      render(
        <PermissionBridge>
          <PermissionConsumer />
        </PermissionBridge>
      );

      // PermissionProvider with loading=true renders loadingFallback (null),
      // so the consumer should not be in the DOM
      expect(screen.queryByTestId('authenticated')).not.toBeInTheDocument();
    });
  });

  /**
   * WHEN auth status transitions to AUTHENTICATED,
   * pass the mapped MediaLakeUser to PermissionProvider.
   *
   * Subscribe to useAuthUser() and useAuthStatus().
   * Recompute MediaLakeUser mapping via memoization.
   */
  describe('AUTHENTICATED status', () => {
    it('provides ability context with viewer permissions', () => {
      mockUseAuthUser.mockReturnValue(createAuthUser({ roles: ['viewer'] }));
      mockUseAuthStatus.mockReturnValue('AUTHENTICATED');

      render(
        <PermissionBridge>
          <PermissionConsumer />
        </PermissionBridge>
      );

      expect(screen.getByTestId('authenticated')).toHaveTextContent('true');
      // Viewer can read assets
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('true');
      // Viewer cannot manage tenants
      expect(screen.getByTestId('can-manage-tenant')).toHaveTextContent('false');
    });

    it('provides ability context with admin permissions', () => {
      mockUseAuthUser.mockReturnValue(createAuthUser({ roles: ['admin'] }));
      mockUseAuthStatus.mockReturnValue('AUTHENTICATED');

      render(
        <PermissionBridge>
          <PermissionConsumer />
        </PermissionBridge>
      );

      expect(screen.getByTestId('authenticated')).toHaveTextContent('true');
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('true');
      expect(screen.getByTestId('can-create-asset')).toHaveTextContent('true');
    });

    it('provides ability context with platform_admin permissions', () => {
      mockUseAuthUser.mockReturnValue(createAuthUser({ roles: ['platform_admin'] }));
      mockUseAuthStatus.mockReturnValue('AUTHENTICATED');

      render(
        <PermissionBridge>
          <PermissionConsumer />
        </PermissionBridge>
      );

      expect(screen.getByTestId('authenticated')).toHaveTextContent('true');
      expect(screen.getByTestId('can-manage-tenant')).toHaveTextContent('true');
    });
  });

  /**
   * WHEN auth status transitions to UNAUTHENTICATED,
   * pass null as the user to PermissionProvider.
   *
   * Null user → CASL ability denies every action-subject.
   * Mapper returns null → PermissionBridge passes null → empty ability.
   */
  describe('UNAUTHENTICATED status', () => {
    it('produces empty ability where all checks return false', () => {
      mockUseAuthUser.mockReturnValue(null);
      mockUseAuthStatus.mockReturnValue('UNAUTHENTICATED');

      render(
        <PermissionBridge>
          <PermissionConsumer />
        </PermissionBridge>
      );

      expect(screen.getByTestId('authenticated')).toHaveTextContent('false');
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('false');
      expect(screen.getByTestId('can-create-asset')).toHaveTextContent('false');
      expect(screen.getByTestId('can-manage-tenant')).toHaveTextContent('false');
      expect(screen.getByTestId('cannot-read-asset')).toHaveTextContent('true');
    });
  });

  /**
   * When mapper returns null due to invalid input,
   * PermissionBridge passes null → empty ability.
   */
  describe('Invalid AuthUser (mapper returns null)', () => {
    it('produces empty ability when AuthUser has empty id', () => {
      mockUseAuthUser.mockReturnValue(createAuthUser({ id: '' }));
      mockUseAuthStatus.mockReturnValue('AUTHENTICATED');

      render(
        <PermissionBridge>
          <PermissionConsumer />
        </PermissionBridge>
      );

      // Mapper returns null for empty id → empty ability
      expect(screen.getByTestId('authenticated')).toHaveTextContent('false');
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('false');
    });

    it('produces empty ability when AuthUser has empty email', () => {
      mockUseAuthUser.mockReturnValue(createAuthUser({ email: '' }));
      mockUseAuthStatus.mockReturnValue('AUTHENTICATED');

      render(
        <PermissionBridge>
          <PermissionConsumer />
        </PermissionBridge>
      );

      expect(screen.getByTestId('authenticated')).toHaveTextContent('false');
      expect(screen.getByTestId('can-read-asset')).toHaveTextContent('false');
    });
  });
});
