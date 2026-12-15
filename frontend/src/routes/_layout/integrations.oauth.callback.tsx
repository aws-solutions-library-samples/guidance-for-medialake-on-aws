import { createFileRoute } from '@tanstack/react-router';
import { OAuthSignInCallbackPage } from '@/features/integrations/components/OAuthSignInCallbackPage';

// Where an integration's OAuth sign-in returns to (the redirect URI the customer
// registers on their own OAuth app). Signed in only: the API binds the sign-in to the
// user who started it. The path must match `OAUTH_CALLBACK_PATH` and the backend's
// `CALLBACK_PATH`.
export const Route = createFileRoute('/_layout/integrations/oauth/callback')({
  component: OAuthSignInCallbackPage,
});
