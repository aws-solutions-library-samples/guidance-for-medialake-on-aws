/**
 * PermissionProvider Component
 *
 * React context provider that creates and manages the CASL ability.
 */

import { useEffect, useMemo, useState } from 'react';
import { AbilityContext, createAbilityFor, updateAbility } from '../ability';
import { UserContext } from '../hooks/usePermission';
import type { MediaLakeUser, PermissionProviderProps } from '../types';

/**
 * Provider component that creates and manages CASL ability based on user context.
 *
 * @param props - Provider props including user and loading state
 *
 * @example
 * <PermissionProvider user={currentUser} loading={isLoading}>
 *   <App />
 * </PermissionProvider>
 */
export function PermissionProvider({
  user,
  loading = false,
  loadingFallback = null,
  children,
}: PermissionProviderProps) {
  // Create ability on mount
  const [ability] = useState(() => createAbilityFor(user));

  // Update ability when user changes
  useEffect(() => {
    updateAbility(ability, user);
  }, [ability, user]);

  // Memoize the user value to prevent unnecessary re-renders
  const userValue = useMemo<MediaLakeUser | null>(() => user, [user]);

  // Show loading fallback while loading
  if (loading) {
    return <>{loadingFallback}</>;
  }

  return (
    <AbilityContext.Provider value={ability}>
      <UserContext.Provider value={userValue}>{children}</UserContext.Provider>
    </AbilityContext.Provider>
  );
}
