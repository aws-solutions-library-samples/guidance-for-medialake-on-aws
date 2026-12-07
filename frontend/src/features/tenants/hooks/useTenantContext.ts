/**
 * useTenantContext — Detect whether a platform admin has switched tenants.
 *
 * Compares the user's "home" tenant (persisted on first authentication)
 * with the currently active tenant from the JWT `custom:tenant_id` claim.
 *
 * If the JWT contains a `custom:home_tenant_id` claim (set by the backend
 * during tenant switch), that value takes precedence.  Otherwise the hook
 * falls back to a localStorage key written on the very first successful
 * authentication.
 */

import { useContext, useMemo, useEffect } from 'react';
import { UserContext } from '@/authorization';
import { useAuthUser } from '@/features/auth/store/authStore';

const HOME_TENANT_STORAGE_KEY = 'medialake:homeTenantId';

/**
 * Returns tenant-switch context for the current user.
 *
 * - `currentTenantId`  — the active tenant from the JWT
 * - `homeTenantId`     — the user's original / home tenant
 * - `isSwitched`       — true when the user is viewing a different tenant
 * - `isPlatformAdmin`  — true if the token carries a platform-plane scope
 */
export function useTenantContext() {
  const user = useAuthUser();

  // Derive home tenant from custom claims or localStorage
  const homeTenantId = useMemo(() => {
    if (!user) return null;

    // Prefer explicit claim from the backend
    const claimHome = user.customClaims?.['custom:home_tenant_id'] as string | undefined;
    if (claimHome) return claimHome;

    // Fall back to localStorage (written on first auth)
    return localStorage.getItem(HOME_TENANT_STORAGE_KEY);
  }, [user]);

  // Persist the home tenant on first authentication
  useEffect(() => {
    if (!user?.tenantId) return;

    const stored = localStorage.getItem(HOME_TENANT_STORAGE_KEY);
    if (!stored) {
      localStorage.setItem(HOME_TENANT_STORAGE_KEY, user.tenantId);
    }
  }, [user?.tenantId]);

  const currentTenantId = user?.tenantId ?? null;

  // Platform operator: the user holds a platform-plane scope (`platform.*:*`,
  // from the `platform-operators` set granted directly in the default tenant).
  // Scopes come from the authorization layer, which parses the token once.
  // Team names and roles are not authority, and tenant admin (`*:*`) does not
  // reach the platform plane.
  const authzUser = useContext(UserContext);
  const isPlatformAdmin = useMemo(
    () => (authzUser?.scopes ?? []).some((scope) => scope.startsWith('platform.')),
    [authzUser]
  );

  const isSwitched = useMemo(() => {
    if (!currentTenantId || !homeTenantId) return false;
    return currentTenantId !== homeTenantId;
  }, [currentTenantId, homeTenantId]);

  return {
    currentTenantId,
    homeTenantId,
    isSwitched,
    isPlatformAdmin,
  };
}
