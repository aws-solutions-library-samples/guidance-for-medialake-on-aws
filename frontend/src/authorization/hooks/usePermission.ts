/**
 * usePermission Hook
 *
 * Unified hook for permission checking with scope utilities.
 * All authorization derives from scopes (permission strings from JWT).
 */

import { useContext, useMemo, useCallback } from 'react';
import { useAbility } from '@casl/react';
import { AbilityContext } from '../ability';
import type { Action, Subject } from '../constants';
import type { AppAbility, AnySubjectInstance, UsePermissionReturn, MediaLakeUser } from '../types';

/**
 * Context for the current user (set by PermissionProvider)
 */
import { createContext } from 'react';
export const UserContext = createContext<MediaLakeUser | null>(null);

/**
 * Hook for permission checking with scope utilities.
 *
 * @returns Permission checking functions and computed properties
 *
 * @example
 * const { can, cannot, hasScope } = usePermission();
 *
 * if (can('update', 'Asset')) {
 *   // Show edit button
 * }
 */
export function usePermission(): UsePermissionReturn {
  const ability = useAbility(AbilityContext) as AppAbility;
  const user = useContext(UserContext);

  /**
   * Check if action is allowed on subject.
   */
  const can = useCallback(
    (action: Action, subject: Subject, field?: string): boolean => {
      return field ? ability.can(action, subject, field) : ability.can(action, subject);
    },
    [ability]
  );

  /**
   * Check if action is denied on subject.
   */
  const cannot = useCallback(
    (action: Action, subject: Subject, field?: string): boolean => {
      return field ? ability.cannot(action, subject, field) : ability.cannot(action, subject);
    },
    [ability]
  );

  /**
   * Check if action is allowed on specific instance.
   */
  const canOnInstance = useCallback(
    <T extends AnySubjectInstance>(action: Action, instance: T): boolean => {
      return ability.can(action, instance as unknown as Subject);
    },
    [ability]
  );

  /**
   * Check if user has specific OAuth scope.
   */
  const hasScope = useCallback(
    (scope: string): boolean => {
      return user?.scopes.includes(scope) ?? false;
    },
    [user]
  );

  /**
   * Combined check: can perform action AND has scope.
   */
  const canWithScope = useCallback(
    (action: Action, subject: Subject, scope: string): boolean => {
      return can(action, subject) && hasScope(scope);
    },
    [can, hasScope]
  );

  // Computed properties
  const computed = useMemo(() => {
    const isAuthenticated = user !== null && user.tenantId !== undefined;

    return { isAuthenticated };
  }, [user]);

  return {
    can,
    cannot,
    canOnInstance,
    hasScope,
    canWithScope,
    ...computed,
  };
}
