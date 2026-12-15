/**
 * OAuth sign-in facts shared by the integration forms, the detail page and the
 * callback page.
 */

/** The web app page the provider returns the browser to. Must match the backend's
 *  `CALLBACK_PATH` (backend/src/integrations/domain/oauth_signin.py) and the redirect
 *  URI the customer registers on their own OAuth app. */
export const OAUTH_CALLBACK_PATH = '/integrations/oauth/callback';

export function oauthRedirectUri(): string {
  return `${window.location.origin}${OAUTH_CALLBACK_PATH}`;
}

/**
 * Providers whose authorize and token addresses and scopes are fixed by the service
 * (backend `domain/oauth_providers.py`). The person types only the client id and
 * secret, plus the provider's optional extra secrets.
 */
export const DEFAULT_URL_PROVIDERS: Record<
  string,
  { extraFields: string[]; fixedFields: string[] }
> = {
  box: {
    extraFields: ['webhookSigningKeyPrimary', 'webhookSigningKeySecondary'],
    fixedFields: ['authorizationUrl', 'tokenUrl', 'scopes'],
  },
};

export function defaultUrlProvider(provider?: string | null) {
  return DEFAULT_URL_PROVIDERS[(provider ?? '').trim().toLowerCase()];
}

/** Credential fields the service writes. A rotation must never send them back. */
export const SERVER_OWNED_CREDENTIAL_FIELDS = ['tokenExpiresAt', 'accessToken', 'refreshToken'];
