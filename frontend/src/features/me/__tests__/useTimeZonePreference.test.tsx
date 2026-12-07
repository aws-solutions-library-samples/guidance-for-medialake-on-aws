/**
 * Time zone preference: picking one applies and saves it; signing in applies the
 * saved one, without discarding a local choice the backend never received.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { clearUnsynced, isUnsynced, markUnsynced } from '@/shared/utils/unsyncedPreference';
import { preferredTimeZone, setPreferredTimeZone } from '@/shared/utils/timeZone';
import type { MeSettings } from '../types/me.types';

const mockMutateAsync = vi.fn();
let mockUser: { id: string; tenantId: string } | null = { id: 'u-1', tenantId: 't-1' };
let mockSettings: Partial<MeSettings> | undefined;

vi.mock('@/features/auth/store/authStore', () => ({ useAuthUser: () => mockUser }));
vi.mock('../api/meHooks', () => ({
  useSettings: () => ({ data: mockSettings }),
  useUpdateSettings: () => ({ mutateAsync: mockMutateAsync }),
}));

import { useChangeTimeZone, useTimeZoneSync } from '../hooks/useTimeZonePreference';

function saved(timezone: string | null): Partial<MeSettings> {
  return { localization: { language: 'en', timezone }, savedNamespaces: ['localization'] };
}

beforeEach(() => {
  mockMutateAsync.mockReset().mockResolvedValue({});
  mockUser = { id: 'u-1', tenantId: 't-1' };
  mockSettings = undefined;
  setPreferredTimeZone(null);
  clearUnsynced('timeZone');
});

describe('useChangeTimeZone', () => {
  it('applies the zone and saves it', async () => {
    const { result } = renderHook(() => useChangeTimeZone());
    act(() => result.current('Europe/Paris'));
    expect(preferredTimeZone()).toBe('Europe/Paris');
    await waitFor(() =>
      expect(mockMutateAsync).toHaveBeenCalledWith({ localization: { timezone: 'Europe/Paris' } })
    );
    await waitFor(() => expect(isUnsynced('timeZone')).toBe(false));
  });

  it('saves null for the device zone', async () => {
    setPreferredTimeZone('Europe/Paris');
    const { result } = renderHook(() => useChangeTimeZone());
    act(() => result.current(null));
    await waitFor(() =>
      expect(mockMutateAsync).toHaveBeenCalledWith({ localization: { timezone: null } })
    );
  });

  it('keeps the change marked unsynced when saving fails', async () => {
    mockMutateAsync.mockRejectedValueOnce(new Error('down'));
    const { result } = renderHook(() => useChangeTimeZone());
    act(() => result.current('Europe/Paris'));
    await waitFor(() => expect(mockMutateAsync).toHaveBeenCalled());
    expect(isUnsynced('timeZone')).toBe(true);
  });
});

describe('useTimeZoneSync', () => {
  it('applies the saved zone', () => {
    mockSettings = saved('Asia/Tokyo');
    renderHook(() => useTimeZoneSync());
    expect(preferredTimeZone()).toBe('Asia/Tokyo');
    expect(mockMutateAsync).not.toHaveBeenCalled();
  });

  it('follows the device when the saved zone is null', () => {
    setPreferredTimeZone('Asia/Tokyo');
    mockSettings = saved(null);
    renderHook(() => useTimeZoneSync());
    expect(preferredTimeZone()).toBeNull();
  });

  it('pushes an unsynced local zone instead of pulling', async () => {
    setPreferredTimeZone('Europe/Paris');
    markUnsynced('timeZone');
    mockSettings = saved('Asia/Tokyo');
    renderHook(() => useTimeZoneSync());
    expect(preferredTimeZone()).toBe('Europe/Paris');
    await waitFor(() =>
      expect(mockMutateAsync).toHaveBeenCalledWith({ localization: { timezone: 'Europe/Paris' } })
    );
  });

  it('uploads the local zone when nothing is saved', async () => {
    setPreferredTimeZone('Europe/Paris');
    mockSettings = { localization: { language: 'en', timezone: null }, savedNamespaces: [] };
    renderHook(() => useTimeZoneSync());
    expect(preferredTimeZone()).toBe('Europe/Paris');
    await waitFor(() => expect(mockMutateAsync).toHaveBeenCalled());
  });

  it('does nothing when nothing is saved and the device zone is in use', () => {
    mockSettings = { localization: { language: 'en', timezone: null }, savedNamespaces: [] };
    renderHook(() => useTimeZoneSync());
    expect(mockMutateAsync).not.toHaveBeenCalled();
  });
});
