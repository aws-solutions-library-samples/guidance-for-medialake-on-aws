/**
 * `useApiKeysEnabled` answers "may this screen offer API keys?" for a member.
 *
 * The screen only hides; the server refuses. So while the read loads, or if it
 * fails, the answer is "yes" and the screen looks the way it did before.
 *
 * `useApiKeysAvailability` adds the third answer, "not known yet", for a control that
 * must not be offered and then taken away (Create and Rotate on the API keys panel).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook } from '@testing-library/react';

const mockMemberSettings = vi.fn();
vi.mock('@/features/tenants/api/tenantHooks', () => ({
  useMemberTenantSettings: () => mockMemberSettings(),
}));

const mockActiveTenant = vi.fn();
vi.mock('@/features/config/api/configHooks', () => ({
  useActiveTenant: () => mockActiveTenant(),
}));

vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: () => true }),
}));

import {
  useApiKeysAvailability,
  useApiKeysEnabled,
  gateApiKeys,
  useCanWithTenantSettings,
} from '../useApiKeysEnabled';

beforeEach(() => {
  vi.clearAllMocks();
  mockActiveTenant.mockReturnValue({ data: { tenantId: 't' }, isLoading: false });
});

describe('useCanWithTenantSettings', () => {
  it('allows ApiKey while API keys are on', () => {
    mockMemberSettings.mockReturnValue({ data: { tenantId: 't', apiKeysEnabled: true } });
    const { can } = renderHook(() => ({ can: useCanWithTenantSettings() })).result.current;
    expect(can('read', 'ApiKey')).toBe(true);
  });

  it('denies ApiKey but nothing else while API keys are off', () => {
    mockMemberSettings.mockReturnValue({ data: { tenantId: 't', apiKeysEnabled: false } });
    const { can } = renderHook(() => ({ can: useCanWithTenantSettings() })).result.current;
    expect(can('read', 'ApiKey')).toBe(false);
    expect(can('read', 'Webhook')).toBe(true);
  });

  it('allows ApiKey while the read has not answered', () => {
    mockMemberSettings.mockReturnValue({ data: undefined, isError: true });
    const { can } = renderHook(() => ({ can: useCanWithTenantSettings() })).result.current;
    expect(can('read', 'ApiKey')).toBe(true);
  });
});

describe('useApiKeysEnabled', () => {
  it('is true while the read loads', () => {
    mockMemberSettings.mockReturnValue({ data: undefined, isLoading: true, isError: false });
    expect(renderHook(() => useApiKeysEnabled()).result.current).toBe(true);
  });

  it('is true when the read fails', () => {
    mockMemberSettings.mockReturnValue({ data: undefined, isLoading: false, isError: true });
    expect(renderHook(() => useApiKeysEnabled()).result.current).toBe(true);
  });

  it('is true when the tenant has API keys on', () => {
    mockMemberSettings.mockReturnValue({ data: { tenantId: 't', apiKeysEnabled: true } });
    expect(renderHook(() => useApiKeysEnabled()).result.current).toBe(true);
  });

  it('is false only when the tenant has API keys off', () => {
    mockMemberSettings.mockReturnValue({ data: { tenantId: 't', apiKeysEnabled: false } });
    expect(renderHook(() => useApiKeysEnabled()).result.current).toBe(false);
  });
});

describe('useApiKeysAvailability', () => {
  const availability = () => renderHook(() => useApiKeysAvailability()).result.current;

  it('is "on" when the tenant has API keys on', () => {
    mockMemberSettings.mockReturnValue({ data: { tenantId: 't', apiKeysEnabled: true } });
    expect(availability()).toBe('on');
  });

  it('is "off" when the tenant has API keys off', () => {
    mockMemberSettings.mockReturnValue({ data: { tenantId: 't', apiKeysEnabled: false } });
    expect(availability()).toBe('off');
  });

  it('is "loading" while the member-settings read is in flight', () => {
    mockMemberSettings.mockReturnValue({ data: undefined, isLoading: true, isError: false });
    expect(availability()).toBe('loading');
  });

  it('is "loading" while the active tenant is still being read', () => {
    // The member-settings read waits for the tenant id, so it is idle, not loading.
    mockActiveTenant.mockReturnValue({ data: undefined, isLoading: true });
    mockMemberSettings.mockReturnValue({ data: undefined, isLoading: false, isError: false });
    expect(availability()).toBe('loading');
  });

  it('is "on" when the read failed, so the screen shows as it always did', () => {
    mockMemberSettings.mockReturnValue({ data: undefined, isLoading: false, isError: true });
    expect(availability()).toBe('on');
  });

  it('is "on" when the active tenant read ended with no tenant', () => {
    // Nothing more will arrive: the member-settings read never starts without a tenant.
    mockActiveTenant.mockReturnValue({ data: undefined, isLoading: false, isError: true });
    mockMemberSettings.mockReturnValue({ data: undefined, isLoading: false, isError: false });
    expect(availability()).toBe('on');
  });

  it('keeps a stored "off" while a refetch is in flight or has failed', () => {
    mockMemberSettings.mockReturnValue({
      data: { tenantId: 't', apiKeysEnabled: false },
      isLoading: false,
      isError: true,
    });
    expect(availability()).toBe('off');
  });
});

describe('gateApiKeys', () => {
  const can = vi.fn(() => true);

  it('returns the permission check unchanged while API keys are on', () => {
    expect(gateApiKeys(can, true)).toBe(can);
  });

  it('denies only the ApiKey subject while API keys are off', () => {
    const gated = gateApiKeys(can, false);
    expect(gated('read', 'ApiKey')).toBe(false);
    expect(gated('read', 'Webhook')).toBe(true);
  });
});
