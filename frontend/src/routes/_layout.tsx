import { createFileRoute, redirect } from '@tanstack/react-router';
import { TenantResolutionGate } from '@/features/config/components/TenantResolutionGate';
import { getAuthSession } from '@/features/auth/store/authStore';

export const Route = createFileRoute('/_layout')({
  /**
   * Auth guard - checks authentication status before loading protected routes
   */
  beforeLoad: async ({ location }) => {
    const session = getAuthSession();

    if (session.status === 'LOADING') {
      return;
    }

    if (session.status !== 'AUTHENTICATED') {
      throw redirect({
        to: '/login',
        search: { redirect: location.href === '/' ? undefined : location.href },
        replace: true,
      });
    }
  },
  // Gate on tenant resolution: renders the lobby/picker (no chrome)
  // when the user has no active tenant, otherwise the normal AppLayout.
  component: TenantResolutionGate,
});
