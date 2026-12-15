/**
 * OAuthSignInCallbackPage: where the provider sends the browser after a sign-in
 * (`/integrations/oauth/callback`, behind login).
 *
 * It hands the one-time code and state to the API, which finishes the sign-in as the
 * signed-in user. The code is removed from the address bar as soon as it is read.
 */
import { useEffect, useState } from 'react';
import { Link } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { Spinner, Surface } from '@/shared/components/ui/primitives';
import { useCompleteOAuthSignIn } from '../api';
import { completeOnce, type CallbackView } from '../oauthCompletion';

const FAILURE_KEYS: Partial<Record<CallbackView['kind'], string>> = {
  cancelled: 'OAUTH.CANCELLED',
  incomplete: 'OAUTH.INCOMPLETE',
  expired: 'OAUTH.EXPIRED',
  mismatch: 'OAUTH.MISMATCH',
  refused: 'OAUTH.REFUSED',
  failed: 'OAUTH.FAILED',
};

export function OAuthSignInCallbackPage() {
  const { t } = useI18n('integrations');
  const complete = useCompleteOAuthSignIn();
  const [view, setView] = useState<CallbackView>({ kind: 'completing' });

  useEffect(() => {
    let live = true;
    void completeOnce(complete.mutateAsync).then((next) => {
      if (live) setView(next);
    });
    return () => {
      live = false;
    };
    // The completion runs once per page life (see oauthCompletion); the mutation's
    // identity changing between renders must not restart it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const failureKey = FAILURE_KEYS[view.kind];

  return (
    <main className="flex min-h-[50vh] items-center justify-center p-6">
      <Surface className="flex max-w-md flex-col gap-3 p-6">
        {view.kind === 'completing' && (
          <p role="status" className="flex items-center gap-2">
            <Spinner size="sm" />
            {t('OAUTH.COMPLETING')}
          </p>
        )}
        {view.kind === 'connected' && (
          <p role="status">
            {view.login ? t('OAUTH.CONNECTED_AS', { login: view.login }) : t('OAUTH.CONNECTED')}
          </p>
        )}
        {failureKey && <p role="alert">{t(failureKey)}</p>}
        {view.kind !== 'completing' && (
          <Link to="/workflows/integrations" className="underline">
            {t('OAUTH.BACK')}
          </Link>
        )}
      </Surface>
    </main>
  );
}
