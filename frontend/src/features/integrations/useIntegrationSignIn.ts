/**
 * Start a provider sign-in for an integration.
 *
 * The API answers with the provider's authorize address (state and PKCE are the
 * service's); the browser then goes there, and the provider returns it to the callback
 * page. `inNewTab` keeps the current page, so a form the person is filling (the
 * connector wizard) is not lost; the sign-in finishes in the other tab.
 */
import { useCallback } from 'react';
import { useStartOAuthSignIn } from './api';

export interface SignInOptions {
  inNewTab?: boolean;
  onStarted?: () => void;
  onError?: () => void;
}

/** Only an https authorize address is followed. */
export function isSafeAuthorizeUrl(value: string): boolean {
  try {
    return new URL(value).protocol === 'https:';
  } catch {
    return false;
  }
}

export function useIntegrationSignIn() {
  const start = useStartOAuthSignIn();
  const signIn = useCallback(
    (integrationId: string, options: SignInOptions = {}) => {
      // A new tab must be opened inside the click's own call stack, or the browser
      // blocks it: open it blank now and point it at the address once known.
      const tab = options.inNewTab ? window.open('', '_blank') : null;
      if (tab) tab.opener = null;
      start.mutate(
        { id: integrationId },
        {
          onSuccess: ({ authorizeUrl }) => {
            if (!isSafeAuthorizeUrl(authorizeUrl)) {
              tab?.close();
              options.onError?.();
              return;
            }
            if (tab) tab.location.href = authorizeUrl;
            else if (options.inNewTab) window.open(authorizeUrl, '_blank', 'noopener');
            else window.location.assign(authorizeUrl);
            options.onStarted?.();
          },
          onError: () => {
            tab?.close();
            options.onError?.();
          },
        }
      );
    },
    [start]
  );
  return { signIn, isPending: start.isPending };
}
