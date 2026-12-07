/**
 * PermissionBridge Component
 *
 * Bridges the Zustand auth store to the CASL PermissionProvider.
 * Subscribes to auth state via atomic selectors and maps AuthUser
 * to MediaLakeUser for the permission system.
 */

import { useMemo } from 'react';
import { useAuthUser, useAuthStatus } from '@/features/auth/store/authStore';
import { mapAuthUserToMediaLakeUser } from '../mappers/mapAuthUser';
import { PermissionProvider } from './PermissionProvider';

interface PermissionBridgeProps {
  children: React.ReactNode;
}

/**
 * Connects the auth store to the CASL permission system.
 *
 * - Subscribes to `useAuthUser()` and `useAuthStatus()` (Zustand atomic selectors)
 * - Memoizes the AuthUser → MediaLakeUser mapping (recomputes only when authUser changes)
 * - Passes mapped user and loading state to PermissionProvider
 *
 * @example
 * <AuthProvider>
 *   <PermissionBridge>
 *     <ThemeProvider>
 *       <RouterProvider router={router} />
 *     </ThemeProvider>
 *   </PermissionBridge>
 * </AuthProvider>
 */
export function PermissionBridge({ children }: PermissionBridgeProps) {
  const authUser = useAuthUser();
  const authStatus = useAuthStatus();

  const mediaLakeUser = useMemo(() => mapAuthUserToMediaLakeUser(authUser), [authUser]);

  const isLoading = authStatus === 'LOADING';

  return (
    <PermissionProvider user={mediaLakeUser} loading={isLoading}>
      {children}
    </PermissionProvider>
  );
}
