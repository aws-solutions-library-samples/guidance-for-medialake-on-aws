/**
 * Auth Providers - Public Exports
 *
 * Cognito is the sole identity provider. The factory exists for env-driven
 * construction; there is no alternative password store.
 */

import type { IAuthProvider } from './IAuthProvider';
import { CognitoAuthProvider, type CognitoProviderConfig } from './CognitoAuthProvider';

export type { IAuthProvider, OAuthProviderConfig, AuthProviderFactory } from './IAuthProvider';
export { CognitoAuthProvider, type CognitoProviderConfig } from './CognitoAuthProvider';

/**
 * Auth provider type. Cognito is the only supported provider.
 */
export type AuthProviderType = 'cognito';

/**
 * Cognito region: the configured one, else the region a user pool id names.
 *
 * A user pool id is `<region>_<id>`, so it names the pool's region even when
 * VITE_AWS_REGION is missing — defaulting straight to us-east-1 pointed a
 * non-us-east-1 environment's sign-in at the wrong regional endpoint.
 */
export function resolveCognitoRegion(
  configuredRegion: string | undefined,
  userPoolId: string
): string {
  return configuredRegion || /^([a-z]{2}(?:-[a-z]+)+-\d+)_/.exec(userPoolId)?.[1] || 'us-east-1';
}

/**
 * Create the Cognito auth provider from environment configuration.
 *
 * Used as a fallback when `aws-exports.json` is unavailable (local dev).
 */
export function createAuthProvider(): IAuthProvider {
  const userPoolId: string = import.meta.env.VITE_COGNITO_USER_POOL_ID || '';
  return new CognitoAuthProvider({
    region: resolveCognitoRegion(import.meta.env.VITE_AWS_REGION, userPoolId),
    userPoolId,
    userPoolClientId: import.meta.env.VITE_COGNITO_USER_POOL_CLIENT_ID || '',
    identityPoolId: import.meta.env.VITE_COGNITO_IDENTITY_POOL_ID || '',
    tokenStorage: import.meta.env.VITE_AUTH_TOKEN_STORAGE || 'sessionStorage',
    encryptionKey: import.meta.env.VITE_AUTH_ENCRYPTION_KEY,
    refreshThresholdSeconds: import.meta.env.VITE_AUTH_REFRESH_THRESHOLD
      ? parseInt(import.meta.env.VITE_AUTH_REFRESH_THRESHOLD, 10)
      : 300,
    oauth: import.meta.env.VITE_COGNITO_OAUTH_DOMAIN
      ? {
          domain: import.meta.env.VITE_COGNITO_OAUTH_DOMAIN,
          redirectSignIn:
            import.meta.env.VITE_COGNITO_OAUTH_REDIRECT_SIGN_IN ||
            `${window.location.origin}/auth/callback`,
          redirectSignOut:
            import.meta.env.VITE_COGNITO_OAUTH_REDIRECT_SIGN_OUT || window.location.origin,
          scopes: (import.meta.env.VITE_COGNITO_OAUTH_SCOPES || 'openid,email,profile').split(','),
        }
      : undefined,
  } as CognitoProviderConfig);
}
