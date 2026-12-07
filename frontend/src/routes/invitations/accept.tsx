import { createFileRoute, redirect } from '@tanstack/react-router';
import { InviteAcceptPage } from '@/features/settings/invitations/components/InviteAcceptPage';
import { getCurrentPath } from '@/features/auth';
import { getAuthSession } from '@/features/auth/store/authStore';

// Invite-accept landing. Authenticated (the invitee signs in first)
// but OUTSIDE _layout so a no-tenant invitee isn't blocked by the tenant gate.
export const Route = createFileRoute('/invitations/accept')({
  beforeLoad: () => {
    const session = getAuthSession();
    if (session.status === 'LOADING') return;
    if (session.status !== 'AUTHENTICATED') {
      const currentPath = getCurrentPath();
      const params = new URLSearchParams();
      if (currentPath && currentPath !== '/') params.set('redirect', currentPath);
      const loginUrl = `/login${params.toString() ? `?${params.toString()}` : ''}`;
      throw redirect({ to: loginUrl as '/login' });
    }
  },
  component: InviteAcceptPage,
});
