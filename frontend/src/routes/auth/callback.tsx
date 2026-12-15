/**
 * OAuth Callback Route (`/auth/callback`)
 *
 * Cognito Hosted UI redirects here with `code` + `state` query params after a
 * successful sign-in. This route exchanges the authorization code for tokens
 * (via `handleOAuthCallback`, which validates the CSRF `state`), establishes the
 * session, and navigates to the post-login redirect target.
 *
 * Fail-closed: on any failure (invalid/expired state → CSRF_ATTACK, code
 * exchange failure, or an OAuth `error` param), the session is reset and the
 * user is routed back to `/login` — no protected content ever renders here.
 *
 * The path (`/auth/callback`) must byte-match the app-client Callback URLs in
 * infra/stacks/auth_stack.py.
 */

import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { useEffect, useRef, useState } from 'react';
import { useI18n } from '@/i18n';
import { useAuth, getRedirectUrl, takeOAuthRedirect, AuthLoadingScreen } from '@/features/auth';
import { logger } from '@/utils/logger';

/**
 * Search params for the OAuth callback route.
 *
 * `code` + `state` are present on success; `error` / `error_description` are
 * present when the Hosted UI itself reports a failure. `redirect` (if present)
 * is the sanitized post-login target.
 */
interface CallbackSearchParams {
  code?: string;
  state?: string;
  error?: string;
  error_description?: string;
  redirect?: string;
}

export const Route = createFileRoute('/auth/callback')({
  validateSearch: (search: Record<string, unknown>): CallbackSearchParams => ({
    code: typeof search.code === 'string' ? search.code : undefined,
    state: typeof search.state === 'string' ? search.state : undefined,
    error: typeof search.error === 'string' ? search.error : undefined,
    error_description:
      typeof search.error_description === 'string' ? search.error_description : undefined,
    redirect: typeof search.redirect === 'string' ? search.redirect : undefined,
  }),
  component: OAuthCallbackPage,
});

/**
 * OAuthCallbackPage
 *
 * Renders a loading screen while the code→token exchange is in flight, then
 * navigates away. Renders a fail-closed error message on failure before
 * bouncing to `/login`.
 */
function OAuthCallbackPage() {
  const navigate = useNavigate();
  const { code, state, error: oauthError, redirect: redirectParam } = Route.useSearch();
  const { handleOAuthCallback } = useAuth();
  const { t } = useI18n('common');

  const [failed, setFailed] = useState(false);
  // Guard against React StrictMode double-invocation / re-renders: the code is
  // single-use, so the exchange must run exactly once.
  const startedRef = useRef(false);

  useEffect(() => {
    if (startedRef.current) {
      return;
    }
    startedRef.current = true;

    const routeToLogin = () => {
      setFailed(true);
      navigate({ to: '/login' as const });
    };

    // Hosted UI reported an error, or required params are missing → fail closed.
    if (oauthError || !code || !state) {
      logger.warn('[OAuthCallback] Missing code/state or Hosted UI error, failing closed', {
        hasCode: Boolean(code),
        hasState: Boolean(state),
        oauthError,
      });
      routeToLogin();
      return;
    }

    let cancelled = false;

    (async () => {
      try {
        await handleOAuthCallback(code, state);
        if (cancelled) return;
        const redirectTo = getRedirectUrl({ redirect: redirectParam ?? takeOAuthRedirect() });
        navigate({ to: redirectTo });
      } catch (err) {
        if (cancelled) return;
        logger.warn('[OAuthCallback] Code exchange failed, failing closed', { error: err });
        routeToLogin();
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [code, state, oauthError, redirectParam, handleOAuthCallback, navigate]);

  if (failed) {
    return (
      <div
        className="fixed inset-0 z-50 flex items-center justify-center bg-background p-4"
        role="alert"
        aria-live="assertive"
      >
        <p className="text-sm text-status-error-text">{t('AUTH.CALLBACK_ERROR')}</p>
      </div>
    );
  }

  return (
    <div aria-busy="true" role="status" aria-live="polite" aria-label={t('AUTH.SIGNING_IN_DESC')}>
      <AuthLoadingScreen message={t('AUTH.SIGNING_IN')} />
    </div>
  );
}
