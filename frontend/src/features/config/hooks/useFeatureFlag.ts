/**
 * useFeatureFlag — read one tenant feature flag to gate behaviour.
 *
 * Flags have existed on `TenantFeatureFlags` for a while, but until this hook
 * **nothing in the app read one to gate behaviour** — there was no
 * `useFeatureFlag` anywhere. This is that generic hook: give it any key on
 * `TenantFeatureFlags` and it reads that flag off the tenant DETAIL payload.
 *
 * Two decisions worth keeping:
 *
 * 1. **Read the DETAIL endpoint, never the list.** `useTenants()` returns the
 *    compact `TenantSummary` (id / name / status / isDefault / createdAt) — it
 *    carries no `featureFlags` at all, so a list-backed flag read would resolve
 *    every flag to its `?? false` fallback.
 * 2. **Return `{ enabled, isResolved }`, not a bare boolean.** While the tenant
 *    detail is in flight a bare boolean reads `false`, so a flag-gated route
 *    would render the OFF branch and then swap — a visible flash of the legacy
 *    screen on every page open. Callers must render nothing (or a neutral
 *    shell) until `isResolved`.
 *
 * `isResolved` is deliberately derived from settled-ness (`isSuccess ||
 * isError`), not from `!isPending`: a disabled query stays `pending` forever in
 * React Query v5, and `GET /tenants/{id}` requires `tenants:read`, so an
 * ordinary entity reader gets a 403. Both of those are *resolved* states — the
 * flag is off (fail-safe: the retained legacy screen is the proven floor) and
 * the page must render, not hang. A 403 settles immediately: the query client's
 * `shouldRetryQuery` never retries a 4xx.
 */

import { useTenant } from '@/features/tenants/api/tenantHooks';
import { useTenantContext } from '@/features/tenants/hooks/useTenantContext';
import type { TenantFeatureFlags } from '../types/config.types';

/** A tenant feature flag read: the value plus whether it is trustworthy yet. */
export interface FeatureFlagState {
  /**
   * The flag's value. `false` until proven otherwise — never read this without
   * checking {@link FeatureFlagState.isResolved} first, or you will render the
   * off-branch during the tenant fetch.
   */
  enabled: boolean;
  /**
   * Whether the flag reflects the tenant's real configuration. `false` while
   * the tenant detail is in flight; `true` once it has settled (including on
   * error, and immediately when there is no active tenant to read).
   */
  isResolved: boolean;
}

/**
 * Read one tenant feature flag for the caller's ACTIVE tenant.
 *
 * @param flag - The flag key on `TenantFeatureFlags`.
 * @returns `{ enabled, isResolved }` — gate on `isResolved` before branching.
 */
export function useFeatureFlag(flag: keyof TenantFeatureFlags): FeatureFlagState {
  const { currentTenantId } = useTenantContext();
  const tenantId = currentTenantId ?? '';
  const { data, isSuccess, isError } = useTenant(tenantId);

  // No active tenant → nothing will ever resolve, so resolve now (flag off)
  // rather than blocking the page on a query that cannot run.
  if (tenantId === '') {
    return { enabled: false, isResolved: true };
  }

  return {
    enabled: data?.featureFlags?.[flag] ?? false,
    isResolved: isSuccess || isError,
  };
}
