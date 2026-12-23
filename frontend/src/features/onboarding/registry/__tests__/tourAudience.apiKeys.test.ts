/**
 * The Settings tour skips its API keys step while the member's tenant has API keys off.
 */
import { describe, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';

const memberSettings = vi.hoisted(() => ({
  value: { data: undefined } as { data?: { tenantId: string; apiKeysEnabled: boolean } },
}));

vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: () => true }),
}));
vi.mock('@/features/tenants/api/tenantHooks', () => ({
  useMemberTenantSettings: () => memberSettings.value,
}));

import { getTour, stepsFor, useTourAudience } from '../registry';

function settingsTourStepIds(): string[] {
  const tour = getTour('settings');
  if (!tour) throw new Error('settings tour is missing');
  const ctx = renderHook(() => useTourAudience()).result.current;
  return stepsFor(tour, ctx).map((s) => s.id);
}

describe('settings tour and API keys', () => {
  it('has an API keys step while API keys are on or unknown', () => {
    memberSettings.value = { data: undefined };
    expect(settingsTourStepIds()).toContain('api-keys');
    memberSettings.value = { data: { tenantId: 't', apiKeysEnabled: true } };
    expect(settingsTourStepIds()).toContain('api-keys');
  });

  it('drops the API keys step while API keys are off', () => {
    memberSettings.value = { data: { tenantId: 't', apiKeysEnabled: false } };
    const ids = settingsTourStepIds();
    expect(ids).not.toContain('api-keys');
    expect(ids).toContain('profile');
  });
});
