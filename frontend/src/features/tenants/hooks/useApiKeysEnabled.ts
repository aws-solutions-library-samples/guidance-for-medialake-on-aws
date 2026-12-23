/**
 * Whether this screen may offer API keys to the signed-in member.
 *
 * A platform administrator can turn API keys off for a tenant (tenant setting
 * `apiKeysEnabled`). The server refuses the work; the screen only hides its entry
 * points. While the member-settings read loads, or if it fails, `useApiKeysEnabled`
 * is `true` so the screen shows as it always did. Navigation uses it: an entry that
 * appeared late on every page load would be worse than one that goes away once.
 */

import { useMemo } from 'react';
import { usePermission, type Action, type Subject } from '@/authorization';
import { useActiveTenant } from '@/features/config/api/configHooks';
import { useMemberTenantSettings } from '@/features/tenants/api/tenantHooks';

export function useApiKeysEnabled(): boolean {
  const { data } = useMemberTenantSettings();
  return data?.apiKeysEnabled !== false;
}

/** `loading` means no answer yet; `on` also covers a read that failed. */
export type ApiKeysAvailability = 'loading' | 'on' | 'off';

/**
 * The same question with a third answer, for a control that must not be offered and
 * then taken away: `loading` until the member-settings read has answered or given up.
 *
 * That read waits for the active tenant, and is idle (not loading) until the tenant id
 * arrives, so the active-tenant read counts as loading too. A stored answer wins over a
 * refetch in flight or a refetch that failed.
 */
export function useApiKeysAvailability(): ApiKeysAvailability {
  const { isLoading: isTenantLoading } = useActiveTenant();
  const { data, isLoading } = useMemberTenantSettings();
  if (data) return data.apiKeysEnabled === false ? 'off' : 'on';
  return isTenantLoading || isLoading ? 'loading' : 'on';
}

type CanFn = (action: Action, subject: Subject) => boolean;

/**
 * The signed-in member's permission check, with the `ApiKey` subject also denied while
 * their tenant has API keys off. Use it where a navigation entry or link is filtered by
 * permission.
 */
export function useCanWithTenantSettings(): CanFn {
  const { can } = usePermission();
  const apiKeysEnabled = useApiKeysEnabled();
  return useMemo(() => gateApiKeys(can, apiKeysEnabled), [can, apiKeysEnabled]);
}

/**
 * A permission check that also says "no" to the `ApiKey` subject while API keys are off.
 * Navigation and link lists filter by permission, so wrapping their `can` hides the
 * API keys entry in every one of them. Returns `can` itself while API keys are on.
 */
export function gateApiKeys<T extends CanFn>(can: T, apiKeysEnabled: boolean): CanFn {
  if (apiKeysEnabled) return can;
  return (action, subject) => subject !== 'ApiKey' && can(action, subject);
}
