/**
 * Unit tests for useTenantContext hook.
 *
 * Verifies tenant-switch context detection:
 * - isSwitched flag based on home vs current tenant
 * - isPlatformAdmin flag based on platform scopes from the authorization layer
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook } from '@testing-library/react';
import { createElement, type ReactNode } from 'react';
import { UserContext, type MediaLakeUser } from '@/authorization';

// Mocks

const mockUseAuthUser = vi.fn();
let mockScopes: string[] = [];
const wrapper = ({ children }: { children: ReactNode }) =>
  createElement(
    UserContext.Provider,
    { value: { scopes: mockScopes } as unknown as MediaLakeUser },
    children
  );
vi.mock('@/features/auth/store/authStore', () => ({
  useAuthUser: () => mockUseAuthUser(),
}));

import { useTenantContext } from '../useTenantContext';

const HOME_TENANT_STORAGE_KEY = 'medialake:homeTenantId';

// Tests

describe('useTenantContext', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });

  afterEach(() => {
    localStorage.clear();
  });

  it('returns isSwitched: false when current tenant matches home tenant', () => {
    // Simulate a user whose home tenant claim matches the JWT tenant
    mockUseAuthUser.mockReturnValue({
      id: 'u-1',
      tenantId: 't-home',
      roles: ['viewer'],
      groups: [],
      customClaims: { 'custom:home_tenant_id': 't-home' },
    });

    const { result } = renderHook(() => useTenantContext(), { wrapper });

    expect(result.current.isSwitched).toBe(false);
    expect(result.current.currentTenantId).toBe('t-home');
    expect(result.current.homeTenantId).toBe('t-home');
  });

  it('returns isSwitched: true when current tenant differs from home tenant', () => {
    // Admin has switched from t-home to t-other
    mockUseAuthUser.mockReturnValue({
      id: 'u-1',
      tenantId: 't-other',
      roles: ['platform_admin'],
      groups: [],
      customClaims: { 'custom:home_tenant_id': 't-home' },
    });

    const { result } = renderHook(() => useTenantContext(), { wrapper });

    expect(result.current.isSwitched).toBe(true);
    expect(result.current.currentTenantId).toBe('t-other');
    expect(result.current.homeTenantId).toBe('t-home');
  });

  const withClaims = (customClaims: Record<string, string>, groups: string[] = []) => {
    const claim = customClaims['custom:permissions'];
    mockScopes = claim ? claim.split(',') : [];
    mockUseAuthUser.mockReturnValue({
      id: 'u-1',
      tenantId: 't-home',
      roles: [],
      groups,
      customClaims,
    });
  };

  it('returns isPlatformAdmin: true when the token carries platform.*:*', () => {
    withClaims({ 'custom:permissions': 'assets:read,platform.*:*' });
    const { result } = renderHook(() => useTenantContext(), { wrapper });
    expect(result.current.isPlatformAdmin).toBe(true);
  });

  it('returns isPlatformAdmin: true for a narrower platform scope', () => {
    withClaims({ 'custom:permissions': 'platform.tenants:read' });
    const { result } = renderHook(() => useTenantContext(), { wrapper });
    expect(result.current.isPlatformAdmin).toBe(true);
  });

  it('returns isPlatformAdmin: false for a tenant admin (*:*)', () => {
    withClaims({ 'custom:permissions': '*:*' });
    const { result } = renderHook(() => useTenantContext(), { wrapper });
    expect(result.current.isPlatformAdmin).toBe(false);
  });

  it('returns isPlatformAdmin: false for a team or group named like an admin team', () => {
    withClaims(
      { 'custom:teams': 'Editors,PlatformAdministrators', 'custom:permissions': 'assets:read' },
      ['PlatformAdministrators', 'platform-administrators']
    );
    const { result } = renderHook(() => useTenantContext(), { wrapper });
    expect(result.current.isPlatformAdmin).toBe(false);
  });

  it('returns isPlatformAdmin: false with no permissions claim', () => {
    withClaims({});
    const { result } = renderHook(() => useTenantContext(), { wrapper });
    expect(result.current.isPlatformAdmin).toBe(false);
  });

  it('falls back to localStorage for home tenant when no claim is present', () => {
    localStorage.setItem(HOME_TENANT_STORAGE_KEY, 't-home');

    mockUseAuthUser.mockReturnValue({
      id: 'u-1',
      tenantId: 't-other',
      roles: ['platform_admin'],
      groups: [],
      customClaims: {},
    });

    const { result } = renderHook(() => useTenantContext(), { wrapper });

    expect(result.current.homeTenantId).toBe('t-home');
    expect(result.current.isSwitched).toBe(true);
  });

  it('returns isSwitched: false when user is null', () => {
    mockUseAuthUser.mockReturnValue(null);

    const { result } = renderHook(() => useTenantContext(), { wrapper });

    expect(result.current.isSwitched).toBe(false);
    expect(result.current.isPlatformAdmin).toBe(false);
    expect(result.current.currentTenantId).toBeNull();
    expect(result.current.homeTenantId).toBeNull();
  });
});
