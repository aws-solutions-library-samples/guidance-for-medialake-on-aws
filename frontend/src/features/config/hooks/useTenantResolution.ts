/**
 * useTenantResolution
 *
 * Decides what a user with NO active tenant should see:
 *   - exactly ONE membership  → auto-select it (silent switch)
 *   - two or more memberships  → show the tenant picker
 *   - zero memberships         → show the no-tenant lobby
 */

import { useEffect, useRef, useState } from 'react';
import {
  getAuthSession,
  getAuthSessionGeneration,
  useAuthSessionGeneration,
  useAuthUser,
} from '@/features/auth/store/authStore';
import { logger } from '@/utils/logger';
import { useMyTenants } from '../api/configHooks';
import { useTenantSwitch } from './useTenantSwitch';

export type TenantResolutionState =
  | { status: 'resolved' }
  | { status: 'loading' }
  | { status: 'auto-binding' }
  | { status: 'picker'; count: number }
  | { status: 'lobby' }
  | { status: 'error'; source: 'memberships' | 'auto-bind'; retry: () => void };

export function useTenantResolution(): TenantResolutionState {
  const user = useAuthUser();
  const sessionGeneration = useAuthSessionGeneration();
  const { data: tenants, isLoading, isError: membershipsFailed, refetch } = useMyTenants();
  const { switchTenant } = useTenantSwitch();
  const attemptedBindRef = useRef<string | null>(null);
  const [retryVersion, setRetryVersion] = useState(0);
  const [autoBindFailure, setAutoBindFailure] = useState<string | null>(null);

  const hasActiveTenant = Boolean(user?.tenantId?.trim());
  const soleTenantId =
    tenants?.length === 1 && typeof tenants[0].tenantId === 'string'
      ? tenants[0].tenantId.trim()
      : null;
  const hasInvalidSoleMembership = tenants?.length === 1 && !soleTenantId;
  const identityKey =
    user?.id && soleTenantId ? `${sessionGeneration}:${user.id}:${soleTenantId}` : null;
  const attemptKey = identityKey ? `${identityKey}:${retryVersion}` : null;

  useEffect(() => {
    if (!attemptKey || hasActiveTenant) {
      if (!identityKey) attemptedBindRef.current = null;
      return;
    }
    if (attemptedBindRef.current === attemptKey) return;

    let cancelled = false;
    attemptedBindRef.current = attemptKey;
    logger.info('[useTenantResolution] Auto-binding sole membership', {
      tenantId: soleTenantId,
    });

    void switchTenant(soleTenantId!).then(
      () => {
        if (cancelled || attemptedBindRef.current !== attemptKey) return;
        const current = getAuthSession();
        const stillOwnsSession =
          getAuthSessionGeneration() === sessionGeneration && current.user?.id === user?.id;
        if (!stillOwnsSession) return;
        if (current.user?.tenantId?.trim() !== soleTenantId) {
          logger.error('[useTenantResolution] Auto-bind did not converge', {
            requestedTenantId: soleTenantId,
            refreshedTenantId: current.user?.tenantId,
          });
          setAutoBindFailure(attemptKey);
        }
      },
      (error) => {
        if (cancelled || attemptedBindRef.current !== attemptKey) return;
        if (
          getAuthSessionGeneration() !== sessionGeneration ||
          getAuthSession().user?.id !== user?.id
        ) {
          return;
        }
        logger.error('[useTenantResolution] Auto-bind failed', { error });
        setAutoBindFailure(attemptKey);
      }
    );

    return () => {
      cancelled = true;
    };
  }, [
    attemptKey,
    hasActiveTenant,
    identityKey,
    sessionGeneration,
    soleTenantId,
    switchTenant,
    user?.id,
  ]);

  if (hasActiveTenant) return { status: 'resolved' };
  if (membershipsFailed) {
    return {
      status: 'error',
      source: 'memberships',
      retry: () => void refetch(),
    };
  }
  if (isLoading || !tenants) return { status: 'loading' };
  if (hasInvalidSoleMembership) {
    return {
      status: 'error',
      source: 'memberships',
      retry: () => void refetch(),
    };
  }
  if (tenants.length === 1) {
    if (autoBindFailure === attemptKey) {
      return {
        status: 'error',
        source: 'auto-bind',
        retry: () => {
          setAutoBindFailure(null);
          setRetryVersion((version) => version + 1);
        },
      };
    }
    return { status: 'auto-binding' };
  }
  if (tenants.length >= 2) return { status: 'picker', count: tenants.length };
  return { status: 'lobby' };
}
