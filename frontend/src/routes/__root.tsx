import { createRootRouteWithContext, Outlet } from '@tanstack/react-router';
import { TanStackRouterDevtools } from '@tanstack/react-router-devtools';
import { AuthStateWatcher } from '@/features/auth';
import type { RouterContext } from '@/router';

export const Route = createRootRouteWithContext<RouterContext>()({
  component: () => (
    <>
      {/* Watch for auth state changes and redirect on session expiry */}
      <AuthStateWatcher />
      <Outlet />
      <TanStackRouterDevtools />
    </>
  ),
});
