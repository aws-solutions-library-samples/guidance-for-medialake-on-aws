import { createFileRoute, redirect } from '@tanstack/react-router';

// Branding is edited on the Appearance page's Branding tab. This route only keeps old
// links working.
export const Route = createFileRoute('/_layout/settings/branding')({
  beforeLoad: () => {
    throw redirect({ to: '/settings/appearance', search: { tab: 'branding' } });
  },
  component: () => null,
});
