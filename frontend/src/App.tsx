import { ThemeProvider } from '@/contexts/ThemeContext';
import { Toaster } from '@/config/design-system';
import { ConfirmHost } from '@/shared/components/feedback';
import { RouterProvider } from '@tanstack/react-router';
import { QueryClientProvider } from '@tanstack/react-query';
import { ReactQueryDevtools } from '@tanstack/react-query-devtools';
import { MotionConfig } from 'framer-motion';
import { ErrorBoundary } from '@/shared/components/errors';
import { queryClient } from '@/lib/queryClient';
import { router } from './router';
import { AuthProvider, type IAuthProvider } from '@/features/auth';
import { PermissionBridge } from '@/authorization';

/**
 * App Props
 */
interface AppProps {
  /** Auth provider instance (e.g., CognitoAuthProvider) */
  authProvider: IAuthProvider;
}

/**
 * Root Application Component
 *
 * Wraps the application with all required providers:
 * - ErrorBoundary: Catches and displays errors gracefully
 * - QueryClientProvider: TanStack Query for server state
 * - AuthProvider: Authentication context with provider abstraction
 * - ThemeProvider: Theme management (dark/light mode)
 * - Toast.Provider: Toast notifications (sonner)
 * - RouterProvider: TanStack Router for navigation
 *
 * Auth_Provider is configured at single configuration point
 */
export default function App({ authProvider }: AppProps) {
  return (
    <ErrorBoundary>
      <QueryClientProvider client={queryClient}>
        <AuthProvider provider={authProvider} queryClient={queryClient}>
          <PermissionBridge>
            <ThemeProvider>
              <MotionConfig reducedMotion="user">
                <Toaster />
                <ConfirmHost />
                <RouterProvider router={router} />
              </MotionConfig>
            </ThemeProvider>
          </PermissionBridge>
        </AuthProvider>
        <ReactQueryDevtools initialIsOpen={false} />
      </QueryClientProvider>
    </ErrorBoundary>
  );
}
