/**
 * OAuthCallbackPage.
 *
 * Reads `state` and `session_id`, then replaces the address with
 * `/oauth/callback` so neither stays in history or reaches a referrer. It
 * completes the sign-in once per page life (the key is minted once, so a
 * re-render replays), then posts `{ attemptId, connectionId, status }` on the
 * `medialake-oauth` channel; the message carries no token and no code.
 */
import { useEffect, useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Spinner, Surface } from '@/shared/components/ui/primitives';
import { completeOnce, readParams, type View } from './oauthCompletion';

export function OAuthCallbackPage() {
  const { t } = useI18n(['agents']);
  const [view, setView] = useState<View>({ kind: 'completing' });

  const run = (retry: boolean) => {
    if (retry) setView({ kind: 'completing' });
    void completeOnce(retry).then(setView);
  };

  useEffect(() => {
    readParams();
    // Drop state and session_id from the address and history.
    if (window.location.search) window.history.replaceState(null, '', '/oauth/callback');
    let live = true;
    void completeOnce(false).then((v) => {
      if (live) setView(v);
    });
    return () => {
      live = false;
    };
  }, []);

  return (
    <main className="flex min-h-[50vh] items-center justify-center p-6">
      <Surface className="flex max-w-md flex-col gap-3 p-6">
        {view.kind === 'completing' && (
          <p role="status" className="flex items-center gap-2">
            <Spinner size="sm" />
            {t('agents:OAUTH.COMPLETING', { defaultValue: 'Finishing sign-in…' })}
          </p>
        )}
        {view.kind === 'connected' && (
          <>
            <p role="status">
              {t('agents:OAUTH.CONNECTED', {
                defaultValue: 'Connected to {{provider}}.',
                provider: view.provider,
              })}
            </p>
            {!view.opened && (
              <>
                <p className="text-sm opacity-70">
                  {t('agents:OAUTH.CLOSE_HINT', {
                    defaultValue:
                      'You can close this window; the page you came from updates by itself.',
                  })}
                </p>
                <a href="/" className="underline">
                  {t('agents:OAUTH.BACK', { defaultValue: 'Back to chat' })}
                </a>
              </>
            )}
          </>
        )}
        {view.kind === 'wrong-user' && (
          <p role="alert">
            {t('agents:OAUTH.WRONG_USER', {
              defaultValue: 'Sign in as the same user who started this.',
            })}
          </p>
        )}
        {view.kind === 'too-late' && (
          <p role="alert">
            {t('agents:OAUTH.TOO_LATE', {
              defaultValue: 'This sign-in took too long. Start again from the chat.',
            })}
          </p>
        )}
        {view.kind === 'incomplete' && (
          <p role="alert">
            {t('agents:OAUTH.INCOMPLETE', { defaultValue: 'This link is incomplete.' })}
          </p>
        )}
        {view.kind === 'failed' && (
          <>
            <p role="alert">
              {t('agents:OAUTH.FAILED', { defaultValue: "The sign-in couldn't be finished." })}
            </p>
            <Button size="sm" onPress={() => run(true)}>
              {t('agents:OAUTH.RETRY', { defaultValue: 'Retry' })}
            </Button>
          </>
        )}
      </Surface>
    </main>
  );
}
