/**
 * CognitoAuthProvider - AWS Cognito implementation of IAuthProvider
 *
 * Implements the authentication adapter pattern for AWS Cognito using AWS Amplify.
 * Maps Cognito-specific responses to normalized types.
 *
 * Uses dynamic imports for AWS Amplify to reduce initial bundle size.
 * Amplify modules are loaded on-demand when auth operations are performed.
 */

import type { IAuthProvider } from './IAuthProvider';
import type {
  AuthTokens,
  AuthUser,
  AuthChallenge,
  SignInResult,
  OAuthCallbackResult,
  RefreshResult,
  ChallengeResult,
  SessionRestoreResult,
  AuthError,
} from '../types';
import { createAuthError } from '../types';
import { TokenManager, type TokenManagerConfig } from '../token-manager/TokenManager';
import { encrypt, decrypt } from '../token-manager/encryption';

// Import from aws-amplify - the monolithic package handles internal config propagation correctly
import { Amplify, type ResourcesConfig } from 'aws-amplify';
import {
  signIn as amplifySignIn,
  signOut as amplifySignOut,
  fetchAuthSession,
  confirmSignIn,
  getCurrentUser,
} from 'aws-amplify/auth';
import { logger } from '@/utils/logger';

let amplifyConfigured = false;

/**
 * Configure Amplify with the given config (idempotent)
 * This must be called before any auth operations
 */
function ensureAmplifyConfigured(config: CognitoProviderConfig) {
  if (amplifyConfigured) {
    return;
  }

  const amplifyConfig: ResourcesConfig = {
    Auth: {
      Cognito: {
        userPoolId: config.userPoolId,
        userPoolClientId: config.userPoolClientId,
        identityPoolId: config.identityPoolId,
        loginWith: config.oauth
          ? {
              oauth: {
                domain: config.oauth.domain,
                scopes: config.oauth.scopes as (
                  'openid' | 'email' | 'phone' | 'profile' | 'aws.cognito.signin.user.admin'
                )[],
                redirectSignIn: [config.oauth.redirectSignIn],
                redirectSignOut: [config.oauth.redirectSignOut],
                responseType: 'code' as const,
              },
            }
          : undefined,
      },
    },
  };

  logger.debug('[CognitoAuthProvider] Configuring Amplify', {
    userPoolId: config.userPoolId,
    userPoolClientId: config.userPoolClientId,
    identityPoolId: config.identityPoolId,
  });

  Amplify.configure(amplifyConfig);
  amplifyConfigured = true;

  logger.debug('[CognitoAuthProvider] Amplify configured successfully');
}

// Type for fetchAuthSession return value
type AuthSession = Awaited<ReturnType<typeof fetchAuthSession>>;

/**
 * Configuration for CognitoAuthProvider
 */
export interface CognitoProviderConfig {
  /** AWS region */
  region: string;
  /** Cognito User Pool ID */
  userPoolId: string;
  /** Cognito User Pool Client ID */
  userPoolClientId: string;
  /** Cognito Identity Pool ID */
  identityPoolId: string;
  /** OAuth configuration */
  oauth?: {
    domain: string;
    redirectSignIn: string;
    redirectSignOut: string;
    scopes: string[];
  };
  /** Token storage strategy */
  tokenStorage: 'memory' | 'localStorage' | 'sessionStorage';
  /** Encryption key for localStorage */
  encryptionKey?: string;
  /** Refresh threshold in seconds (default: 300) */
  refreshThresholdSeconds?: number;
}

/**
 * CognitoAuthProvider - Concrete implementation of IAuthProvider for AWS Cognito
 */
export class CognitoAuthProvider implements IAuthProvider {
  private tokenManager: TokenManager;
  private config: CognitoProviderConfig;
  private initialized = false;

  constructor(config: CognitoProviderConfig) {
    this.config = config;

    // Create TokenManager with appropriate config
    const tokenManagerConfig: TokenManagerConfig = {
      storage: config.tokenStorage,
      encryptionKey: config.encryptionKey,
      refreshThresholdSeconds: config.refreshThresholdSeconds ?? 300,
      storageKey: 'cognito_auth_tokens',
    };

    this.tokenManager = new TokenManager(tokenManagerConfig);

    // Set encryption functions if using localStorage
    if (config.tokenStorage === 'localStorage') {
      this.tokenManager.setEncryptionFunctions(encrypt, decrypt);
    }
  }

  // Lifecycle Methods

  /**
   * Initialize the Cognito provider
   * Configures AWS Amplify with Cognito settings
   * Dynamically loads Amplify modules on first initialization
   */
  async initialize(): Promise<void> {
    if (this.initialized) {
      return;
    }

    // Configure Amplify with our settings (synchronous)
    ensureAmplifyConfigured(this.config);
    this.initialized = true;
  }

  /**
   * Ensure Amplify is configured before any auth operation
   * This is called internally by all auth methods to handle the case
   * where an auth operation is called before explicit initialization
   */
  private ensureConfigured(): void {
    ensureAmplifyConfigured(this.config);
  }

  /**
   * Clean up the provider
   */
  async destroy(): Promise<void> {
    this.tokenManager.clear();
    this.initialized = false;
  }

  // Session Management

  /**
   * Restore session from storage
   */
  async restoreSession(): Promise<SessionRestoreResult | null> {
    try {
      // Ensure Amplify is configured before any auth operation
      this.ensureConfigured();

      // Try to get current session from Amplify
      // This may return empty tokens if user is not authenticated
      let session;
      try {
        session = await fetchAuthSession({ forceRefresh: false });
      } catch {
        // User is not authenticated - this is expected for unauthenticated users
        logger.debug('[CognitoAuthProvider] No existing session found');
        return null;
      }

      if (!session.tokens) {
        // No session exists - this is normal for unauthenticated users
        return null;
      }

      // Judge expiry by the tokens Amplify just returned. The TokenManager is
      // empty in a new tab, so asking it would force a refresh round trip on
      // every fresh page load even when the restored tokens are still valid.
      const tokens = this.extractTokens(session);
      if (tokens.expiresIn <= 0) {
        // Attempt refresh
        try {
          const refreshedSession = await fetchAuthSession({ forceRefresh: true });
          if (!refreshedSession.tokens) {
            return null;
          }
          const refreshedTokens = this.extractTokens(refreshedSession);
          this.tokenManager.setTokens(refreshedTokens);

          const user = await this.getCurrentAuthUser();
          return { user, tokens: refreshedTokens };
        } catch {
          return null;
        }
      }

      this.tokenManager.setTokens(tokens);
      const user = await this.getCurrentAuthUser();
      return { user, tokens };
    } catch {
      return null;
    }
  }

  // Authentication Methods

  /**
   * Sign in with email and password
   */
  async signIn(email: string, password: string): Promise<SignInResult> {
    try {
      logger.debug('[CognitoAuthProvider] signIn called', { email });

      this.ensureConfigured();

      logger.debug('[CognitoAuthProvider] Calling Amplify signIn...');

      const result = await amplifySignIn({
        username: email,
        password,
      });

      logger.debug('[CognitoAuthProvider] signIn result', {
        isSignedIn: result.isSignedIn,
        nextStep: result.nextStep,
      });

      // Handle challenges
      if (
        result.nextStep.signInStep === 'CONFIRM_SIGN_IN_WITH_SMS_CODE' ||
        result.nextStep.signInStep === 'CONFIRM_SIGN_IN_WITH_TOTP_CODE'
      ) {
        const challenge: AuthChallenge = {
          type: 'MFA',
          session: '', // Amplify manages session internally
          metadata: {
            codeDeliveryDetails: result.nextStep,
          },
        };
        return { challenge };
      }

      if (result.nextStep.signInStep === 'CONFIRM_SIGN_IN_WITH_NEW_PASSWORD_REQUIRED') {
        const challenge: AuthChallenge = {
          type: 'NEW_PASSWORD',
          session: '',
          metadata: {
            requiredAttributes: result.nextStep.missingAttributes || [],
          },
        };
        return { challenge };
      }

      if (result.isSignedIn) {
        // Get tokens and user
        const session = await fetchAuthSession();
        if (!session.tokens) {
          throw createAuthError('UNKNOWN_ERROR', 'No tokens received after sign-in');
        }

        const tokens = this.extractTokens(session);
        this.tokenManager.setTokens(tokens);

        const user = await this.getCurrentAuthUser();
        return { user, tokens };
      }

      throw createAuthError('UNKNOWN_ERROR', 'Unexpected sign-in state');
    } catch (error) {
      throw this.mapCognitoError(error);
    }
  }

  /**
   * Sign out the current user
   */
  async signOut(): Promise<void> {
    try {
      this.ensureConfigured();

      await amplifySignOut({ global: true });
      this.tokenManager.clear();
    } catch (error) {
      // Still clear local tokens even if global sign-out fails
      this.tokenManager.clear();
      throw this.mapCognitoError(error);
    }
  }

  // OAuth Methods

  /**
   * Generate OAuth sign-in URL with PKCE and state parameter
   */
  async getOAuthSignInUrl(provider: string): Promise<string> {
    if (!this.config.oauth) {
      throw createAuthError('UNKNOWN_ERROR', 'OAuth not configured');
    }

    // Generate PKCE code verifier and challenge
    const codeVerifier = this.generateCodeVerifier();
    const codeChallenge = await this.generateCodeChallenge(codeVerifier);

    // Generate and store state
    const state = this.tokenManager.generateState();
    this.tokenManager.storeState(state, 10 * 60 * 1000, codeVerifier);

    // Build OAuth URL
    const params = new URLSearchParams({
      response_type: 'code',
      client_id: this.config.userPoolClientId,
      redirect_uri: this.config.oauth.redirectSignIn,
      scope: this.config.oauth.scopes.join(' '),
      state,
      code_challenge: codeChallenge,
      code_challenge_method: 'S256',
      identity_provider: provider,
    });

    return `https://${this.config.oauth.domain}/oauth2/authorize?${params.toString()}`;
  }

  /**
   * Handle OAuth callback
   */
  async handleOAuthCallback(code: string, state: string): Promise<OAuthCallbackResult> {
    // Validate state
    if (!this.tokenManager.validateState(state)) {
      throw createAuthError('CSRF_ATTACK', 'Invalid or expired state parameter');
    }

    // Get code verifier for PKCE
    const codeVerifier = this.tokenManager.getCodeVerifier(state);

    if (!this.config.oauth) {
      throw createAuthError('UNKNOWN_ERROR', 'OAuth not configured');
    }

    try {
      // Exchange code for tokens
      const tokenEndpoint = `https://${this.config.oauth.domain}/oauth2/token`;
      const response = await fetch(tokenEndpoint, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/x-www-form-urlencoded',
        },
        body: new URLSearchParams({
          grant_type: 'authorization_code',
          client_id: this.config.userPoolClientId,
          code,
          redirect_uri: this.config.oauth.redirectSignIn,
          ...(codeVerifier && { code_verifier: codeVerifier }),
        }),
      });

      if (!response.ok) {
        throw createAuthError('UNKNOWN_ERROR', 'Failed to exchange authorization code');
      }

      const tokenData = await response.json();

      const tokens: AuthTokens = {
        accessToken: tokenData.access_token,
        idToken: tokenData.id_token,
        refreshToken: tokenData.refresh_token,
        expiresIn: tokenData.expires_in,
        tokenType: tokenData.token_type || 'Bearer',
        issuedAt: Math.floor(Date.now() / 1000),
      };

      this.tokenManager.setTokens(tokens);

      // Extract user from tokens (identity from ID token, authz from access token)
      const user = this.extractUserFromTokens(tokens.idToken!, tokens.accessToken);

      return { user, tokens };
    } catch (error) {
      throw this.mapCognitoError(error);
    }
  }

  // Token Management

  /**
   * Refresh tokens
   */
  async refreshTokens(): Promise<RefreshResult> {
    // Ensure configured before token refresh
    this.ensureConfigured();

    return this.tokenManager
      .coordinateRefresh(async () => {
        try {
          const session = await fetchAuthSession({ forceRefresh: true });

          if (!session.tokens) {
            throw createAuthError('REFRESH_TOKEN_EXPIRED', 'Failed to refresh tokens');
          }

          const tokens = this.extractTokens(session);
          return tokens;
        } catch (error) {
          throw this.mapCognitoError(error);
        }
      })
      .then(async (tokens) => {
        const user = await this.getCurrentAuthUser();
        return { tokens, user };
      });
  }

  /**
   * Get access token, optionally forcing refresh
   *
   * Note: For API Gateway Cognito authorizers without OAuth scopes configured,
   * we return the ID token instead of the access token. API Gateway expects
   * an identity token when no scopes are specified.
   */
  async getAccessToken(forceRefresh = false): Promise<string> {
    if (forceRefresh || this.tokenManager.isExpiredOrNearExpiry()) {
      const { tokens } = await this.refreshTokens();
      return tokens.accessToken;
    }

    const tokens = this.tokenManager.getTokens();
    if (!tokens) {
      throw createAuthError('UNAUTHORIZED', 'No tokens available');
    }

    // Return access token for custom Lambda authorizer
    return tokens.accessToken;
  }

  // Challenge Response Methods

  /**
   * Respond to authentication challenge
   */
  async respondToChallenge(
    type: string,
    response: Record<string, string>,
    session: string
  ): Promise<ChallengeResult> {
    // Session parameter is kept for interface compatibility but Amplify manages sessions internally
    void session;
    try {
      this.ensureConfigured();

      let result;

      if (type === 'MFA') {
        result = await confirmSignIn({
          challengeResponse: response.code,
        });
      } else if (type === 'NEW_PASSWORD') {
        result = await confirmSignIn({
          challengeResponse: response.newPassword,
        });
      } else {
        throw createAuthError('UNKNOWN_ERROR', `Unknown challenge type: ${type}`);
      }

      if (!result.isSignedIn) {
        throw createAuthError('INVALID_CODE', 'Challenge response failed');
      }

      const session = await fetchAuthSession();
      if (!session.tokens) {
        throw createAuthError('UNKNOWN_ERROR', 'No tokens received after challenge');
      }

      const tokens = this.extractTokens(session);
      this.tokenManager.setTokens(tokens);

      const user = await this.getCurrentAuthUser();
      return { user, tokens };
    } catch (error) {
      throw this.mapCognitoError(error);
    }
  }

  // Password Management Methods

  // Private Helper Methods

  /**
   * Extract normalized AuthTokens from Amplify session
   */
  private extractTokens(session: AuthSession): AuthTokens {
    const tokens = session.tokens!;
    const accessToken = tokens.accessToken;
    const idToken = tokens.idToken;

    return {
      accessToken: accessToken.toString(),
      idToken: idToken?.toString(),
      refreshToken: undefined, // Amplify manages refresh tokens internally
      expiresIn: accessToken.payload.exp
        ? Number(accessToken.payload.exp) - Math.floor(Date.now() / 1000)
        : 3600,
      tokenType: 'Bearer',
      issuedAt: Math.floor(Date.now() / 1000),
    };
  }

  /**
   * Get current authenticated user
   */
  private async getCurrentAuthUser(): Promise<AuthUser> {
    this.ensureConfigured();

    await getCurrentUser();
    const session = await fetchAuthSession();

    if (!session.tokens?.idToken || !session.tokens?.accessToken) {
      throw createAuthError('UNAUTHORIZED', 'No ID/access token available');
    }

    return this.extractUserFromTokens(
      session.tokens.idToken.toString(),
      session.tokens.accessToken.toString()
    );
  }

  /**
   * Extract normalized AuthUser from the ID and access tokens.
   *
   * Identity claims (including the active tenant) come exclusively from the ID
   * token. Authorization claims come exclusively from the access token, which
   * is the token presented to the API Gateway custom authorizer.
   */
  private extractUserFromTokens(idToken: string, accessToken: string): AuthUser {
    const idPayload = this.decodeJwtPayload(idToken);
    const accessPayload = this.decodeJwtPayload(accessToken);
    const tenantId =
      typeof idPayload['custom:tenant_id'] === 'string' ? idPayload['custom:tenant_id'].trim() : '';

    return {
      id: typeof idPayload.sub === 'string' ? idPayload.sub : '',
      email: typeof idPayload.email === 'string' ? idPayload.email : '',
      tenantId,
      name:
        typeof idPayload.name === 'string'
          ? idPayload.name
          : typeof idPayload.preferred_username === 'string'
            ? idPayload.preferred_username
            : undefined,
      teams: this.extractTeams(accessPayload),
      roles: [],
      customClaims: this.extractCustomClaims(accessPayload),
    };
  }

  /**
   * The user's team ids in the active tenant, from the custom:teams claim
   * (comma-separated). cognito:groups is never read: groups are pool-wide names
   * shared by every tenant, not team membership.
   */
  private extractTeams(payload: Record<string, unknown>): string[] {
    const teams = payload['custom:teams'];
    if (typeof teams !== 'string') return [];
    return teams
      .split(',')
      .map((t) => t.trim())
      .filter(Boolean);
  }

  /**
   * Extract custom claims (excluding standard claims)
   */
  private extractCustomClaims(payload: Record<string, unknown>): Record<string, unknown> {
    const standardClaims = [
      'sub',
      'email',
      'name',
      'preferred_username',
      'cognito:groups',
      'iss',
      'aud',
      'exp',
      'iat',
      'auth_time',
      'token_use',
      'email_verified',
      'phone_number',
      'phone_number_verified',
    ];

    const customClaims: Record<string, unknown> = {};
    for (const [key, value] of Object.entries(payload)) {
      if (!standardClaims.includes(key) && key.startsWith('custom:')) {
        customClaims[key] = value;
      }
    }
    return customClaims;
  }

  /**
   * Decode JWT payload (without verification - Amplify handles verification)
   */
  private decodeJwtPayload(token: string): Record<string, unknown> {
    const parts = token.split('.');
    if (parts.length !== 3) {
      return {};
    }

    try {
      const payload = parts[1];
      const decoded = atob(payload.replace(/-/g, '+').replace(/_/g, '/'));
      return JSON.parse(decoded);
    } catch {
      return {};
    }
  }

  /**
   * Generate PKCE code verifier
   */
  private generateCodeVerifier(): string {
    const array = new Uint8Array(32);
    crypto.getRandomValues(array);
    return this.base64UrlEncode(array);
  }

  /**
   * Generate PKCE code challenge from verifier
   */
  private async generateCodeChallenge(verifier: string): Promise<string> {
    const encoder = new TextEncoder();
    const data = encoder.encode(verifier);
    const hash = await crypto.subtle.digest('SHA-256', data);
    return this.base64UrlEncode(new Uint8Array(hash));
  }

  /**
   * Base64 URL encode
   */
  private base64UrlEncode(array: Uint8Array): string {
    const base64 = btoa(String.fromCharCode(...array));
    return base64.replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  /**
   * Map Cognito errors to AuthError
   */
  private mapCognitoError(error: unknown): never {
    if (isAuthError(error)) throw error;
    const mapped = this.toAuthError(error);
    // Keep the Cognito error name so a screen can pick its own message.
    throw { ...mapped, details: { name: cognitoErrorName(error) } };
  }

  private toAuthError(error: unknown): AuthError {
    const errorName = cognitoErrorName(error);
    const errorMessage =
      (error as { message?: string } | null)?.message || 'An unknown error occurred';

    // Log errors via centralized logger - only logs in development mode
    logger.error('[CognitoAuthProvider] Auth error', { errorName, errorMessage });
    logger.debug('[CognitoAuthProvider] Full error details', { error });

    switch (errorName) {
      case 'NotAuthorizedException':
        return createAuthError('INVALID_CREDENTIALS', errorMessage);
      case 'UserNotFoundException':
        return createAuthError('USER_NOT_FOUND', errorMessage);
      case 'UserNotConfirmedException':
        return createAuthError('INVALID_CREDENTIALS', errorMessage, {
          userFacingMessage: 'Please verify your email before signing in.',
        });
      case 'CodeMismatchException':
      case 'ExpiredCodeException':
        return createAuthError('INVALID_CODE', errorMessage);
      case 'InvalidPasswordException':
        return createAuthError('INVALID_CREDENTIALS', errorMessage, {
          userFacingMessage: 'Password does not meet requirements.',
        });
      case 'LimitExceededException':
      case 'TooManyRequestsException':
      case 'TooManyFailedAttemptsException':
        return createAuthError('UNKNOWN_ERROR', errorMessage, {
          isRetryable: true,
          userFacingMessage: 'Too many attempts. Please try again later.',
        });
      case 'NetworkError':
      case 'TypeError': // Often indicates network issues
        return createAuthError('NETWORK_ERROR', errorMessage, {
          userFacingMessage: 'Unable to connect. Please check your internet connection.',
        });
      case 'UserAlreadyAuthenticatedException':
        return createAuthError('UNKNOWN_ERROR', errorMessage, {
          userFacingMessage: 'You are already signed in.',
        });
      case 'InvalidParameterException':
        return createAuthError('INVALID_CREDENTIALS', errorMessage, {
          userFacingMessage: 'Please check your email and password format.',
        });
      case 'ResourceNotFoundException':
        return createAuthError('UNKNOWN_ERROR', errorMessage, {
          userFacingMessage: 'Authentication service is not configured correctly.',
        });
      default:
        // Never expose internal error details to users in production
        return createAuthError('UNKNOWN_ERROR', errorMessage, {
          userFacingMessage: 'An unexpected error occurred. Please try again.',
        });
    }
  }
}

function isAuthError(error: unknown): error is AuthError {
  return !!error && typeof error === 'object' && 'code' in error && 'userFacingMessage' in error;
}

/** Name of a Cognito / Amplify error (`name`, or the older `code`). */
export function cognitoErrorName(error: unknown): string {
  const e = error as { name?: string; code?: string } | null;
  return e?.name || e?.code || '';
}
