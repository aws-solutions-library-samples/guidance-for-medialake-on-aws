import { createFileRoute } from '@tanstack/react-router';
import { OAuthCallbackPage } from '@/features/agents/connections/OAuthCallbackPage';

// The OAuth landing route, the workload identity's only return URL.
// Signed in only: completing a sign-in binds it to the signed-in user.
export const Route = createFileRoute('/_layout/oauth/callback')({
  component: OAuthCallbackPage,
});
