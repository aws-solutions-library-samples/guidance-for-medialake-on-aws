/**
 * MockAuthProvider - Test Implementation
 *
 * A configurable mock implementation of IAuthProvider for testing components
 * in isolation. Supports success, error, and challenge scenarios.
 */

import type { IAuthProvider } from '../../providers/IAuthProvider';
import type {
  AuthTokens,
  AuthUser,
  AuthError,
  AuthChallenge,
  AuthErrorCode,
  SignInResult,
  OAuthCallbackResult,
  RefreshResult,
  ChallengeResult,
  SessionRestoreResult,
} from '../../types';
import { createAuthError } from '../../types';

/**
 * Configuration for mock responses
 */
export interface MockAuthConfig {
  /** Simulated delay in milliseconds for async operations */
  delay?: number;
  /** Default user to return on successful operations */
  defaultUser?: AuthUser;
  /** Default tokens to return on successful operations */
  defaultTokens?: AuthTokens;
}

/**
 * Configuration for individual method behavior
 */
export interface MockMethodBehavior<T> {
  /** Whether the method should succeed */
  shouldSucceed: boolean;
  /** Response to return on success */
  response?: T;
  /** Error to throw on failure */
  error?: AuthError;
  /** Challenge to return (for sign-in) */
  challenge?: AuthChallenge;
}

/**
 * Tracks method calls for assertions
 */
export interface MockCallRecord {
  method: string;
  args: unknown[];
  timestamp: number;
}

/**
 * Creates a default mock user for testing
 */
export function createMockUser(overrides?: Partial<AuthUser>): AuthUser {
  return {
    id: 'mock-user-id',
    email: 'test@example.com',
    tenantId: 'default',
    name: 'Test User',
    teams: ['users'],
    roles: ['user'],
    customClaims: {},
    ...overrides,
  };
}

/**
 * Creates default mock tokens for testing
 */
export function createMockTokens(overrides?: Partial<AuthTokens>): AuthTokens {
  return {
    accessToken: 'mock-access-token',
    idToken: 'mock-id-token',
    refreshToken: 'mock-refresh-token',
    expiresIn: 3600,
    tokenType: 'Bearer',
    issuedAt: Date.now(),
    ...overrides,
  };
}

/**
 * Creates a mock challenge for testing MFA/password flows
 */
export function createMockChallenge(
  type: 'MFA' | 'NEW_PASSWORD' | 'DEVICE_CONFIRMATION' = 'MFA',
  overrides?: Partial<AuthChallenge>
): AuthChallenge {
  return {
    type,
    session: 'mock-challenge-session',
    metadata: {},
    ...overrides,
  };
}

/**
 * MockAuthProvider - Configurable test implementation of IAuthProvider
 *
 * Usage:
 * ```typescript
 * const mockProvider = new MockAuthProvider();
 *
 * // Configure success scenario
 * mockProvider.setSignInBehavior({
 *   shouldSucceed: true,
 *   response: { user: mockUser, tokens: mockTokens }
 * });
 *
 * // Configure error scenario
 * mockProvider.setSignInBehavior({
 *   shouldSucceed: false,
 *   error: createAuthError('INVALID_CREDENTIALS', 'Wrong password')
 * });
 *
 * // Configure challenge scenario
 * mockProvider.setSignInBehavior({
 *   shouldSucceed: true,
 *   challenge: createMockChallenge('MFA')
 * });
 * ```
 */
export class MockAuthProvider implements IAuthProvider {
  private config: MockAuthConfig;
  private callHistory: MockCallRecord[] = [];
  private initialized = false;

  // Method behaviors - configurable per method
  private signInBehavior: MockMethodBehavior<SignInResult> | null = null;
  private signOutBehavior: MockMethodBehavior<void> | null = null;
  private restoreSessionBehavior: MockMethodBehavior<SessionRestoreResult | null> | null = null;
  private refreshTokensBehavior: MockMethodBehavior<RefreshResult> | null = null;
  private getAccessTokenBehavior: MockMethodBehavior<string> | null = null;
  private getOAuthSignInUrlBehavior: MockMethodBehavior<string> | null = null;
  private handleOAuthCallbackBehavior: MockMethodBehavior<OAuthCallbackResult> | null = null;
  private respondToChallengeBehavior: MockMethodBehavior<ChallengeResult> | null = null;

  constructor(config: MockAuthConfig = {}) {
    this.config = {
      delay: 0,
      defaultUser: createMockUser(),
      defaultTokens: createMockTokens(),
      ...config,
    };
  }

  // Configuration Methods

  /**
   * Set the behavior for signIn method
   */
  setSignInBehavior(behavior: MockMethodBehavior<SignInResult>): void {
    this.signInBehavior = behavior;
  }

  /**
   * Set the behavior for signOut method
   */
  setSignOutBehavior(behavior: MockMethodBehavior<void>): void {
    this.signOutBehavior = behavior;
  }

  /**
   * Set the behavior for restoreSession method
   */
  setRestoreSessionBehavior(behavior: MockMethodBehavior<SessionRestoreResult | null>): void {
    this.restoreSessionBehavior = behavior;
  }

  /**
   * Set the behavior for refreshTokens method
   */
  setRefreshTokensBehavior(behavior: MockMethodBehavior<RefreshResult>): void {
    this.refreshTokensBehavior = behavior;
  }

  /**
   * Set the behavior for getAccessToken method
   */
  setGetAccessTokenBehavior(behavior: MockMethodBehavior<string>): void {
    this.getAccessTokenBehavior = behavior;
  }

  /**
   * Set the behavior for getOAuthSignInUrl method
   */
  setGetOAuthSignInUrlBehavior(behavior: MockMethodBehavior<string>): void {
    this.getOAuthSignInUrlBehavior = behavior;
  }

  /**
   * Set the behavior for handleOAuthCallback method
   */
  setHandleOAuthCallbackBehavior(behavior: MockMethodBehavior<OAuthCallbackResult>): void {
    this.handleOAuthCallbackBehavior = behavior;
  }

  /**
   * Set the behavior for respondToChallenge method
   */
  setRespondToChallengeBehavior(behavior: MockMethodBehavior<ChallengeResult>): void {
    this.respondToChallengeBehavior = behavior;
  }

  /**
   * Reset all behaviors to default (success with default user/tokens)
   */
  resetBehaviors(): void {
    this.signInBehavior = null;
    this.signOutBehavior = null;
    this.restoreSessionBehavior = null;
    this.refreshTokensBehavior = null;
    this.getAccessTokenBehavior = null;
    this.getOAuthSignInUrlBehavior = null;
    this.handleOAuthCallbackBehavior = null;
    this.respondToChallengeBehavior = null;
  }

  // Call History Methods

  /**
   * Get all recorded method calls
   */
  getCallHistory(): MockCallRecord[] {
    return [...this.callHistory];
  }

  /**
   * Get calls for a specific method
   */
  getCallsFor(method: string): MockCallRecord[] {
    return this.callHistory.filter((call) => call.method === method);
  }

  /**
   * Check if a method was called
   */
  wasCalled(method: string): boolean {
    return this.callHistory.some((call) => call.method === method);
  }

  /**
   * Get the number of times a method was called
   */
  getCallCount(method: string): number {
    return this.getCallsFor(method).length;
  }

  /**
   * Clear call history
   */
  clearCallHistory(): void {
    this.callHistory = [];
  }

  /**
   * Check if provider is initialized
   */
  isInitialized(): boolean {
    return this.initialized;
  }

  // Private Helpers

  private recordCall(method: string, args: unknown[]): void {
    this.callHistory.push({
      method,
      args,
      timestamp: Date.now(),
    });
  }

  private async simulateDelay(): Promise<void> {
    if (this.config.delay && this.config.delay > 0) {
      await new Promise((resolve) => setTimeout(resolve, this.config.delay));
    }
  }

  private async handleBehavior<T>(
    behavior: MockMethodBehavior<T> | null,
    defaultResponse: T
  ): Promise<T> {
    await this.simulateDelay();

    if (!behavior) {
      return defaultResponse;
    }

    if (!behavior.shouldSucceed && behavior.error) {
      throw behavior.error;
    }

    return behavior.response ?? defaultResponse;
  }

  // IAuthProvider Implementation

  async initialize(): Promise<void> {
    this.recordCall('initialize', []);
    await this.simulateDelay();
    this.initialized = true;
  }

  async destroy(): Promise<void> {
    this.recordCall('destroy', []);
    await this.simulateDelay();
    this.initialized = false;
  }

  async restoreSession(): Promise<SessionRestoreResult | null> {
    this.recordCall('restoreSession', []);

    if (this.restoreSessionBehavior) {
      await this.simulateDelay();

      if (!this.restoreSessionBehavior.shouldSucceed && this.restoreSessionBehavior.error) {
        throw this.restoreSessionBehavior.error;
      }

      return this.restoreSessionBehavior.response ?? null;
    }

    // Default: return stored session
    await this.simulateDelay();
    return {
      user: this.config.defaultUser!,
      tokens: this.config.defaultTokens!,
    };
  }

  async signIn(email: string, password: string): Promise<SignInResult> {
    this.recordCall('signIn', [email, password]);

    if (this.signInBehavior) {
      await this.simulateDelay();

      if (!this.signInBehavior.shouldSucceed && this.signInBehavior.error) {
        throw this.signInBehavior.error;
      }

      // Return challenge if configured
      if (this.signInBehavior.challenge) {
        return { challenge: this.signInBehavior.challenge };
      }

      return (
        this.signInBehavior.response ?? {
          user: this.config.defaultUser!,
          tokens: this.config.defaultTokens!,
        }
      );
    }

    // Default: successful sign-in
    await this.simulateDelay();
    return {
      user: this.config.defaultUser!,
      tokens: this.config.defaultTokens!,
    };
  }

  async signOut(): Promise<void> {
    this.recordCall('signOut', []);
    await this.handleBehavior(this.signOutBehavior, undefined);
  }

  async getOAuthSignInUrl(provider: string): Promise<string> {
    this.recordCall('getOAuthSignInUrl', [provider]);

    const defaultUrl = `https://auth.example.com/oauth2/authorize?provider=${provider}&state=mock-state&code_challenge=mock-challenge`;

    return this.handleBehavior(this.getOAuthSignInUrlBehavior, defaultUrl);
  }

  async handleOAuthCallback(code: string, state: string): Promise<OAuthCallbackResult> {
    this.recordCall('handleOAuthCallback', [code, state]);

    const defaultResult: OAuthCallbackResult = {
      user: this.config.defaultUser!,
      tokens: this.config.defaultTokens!,
    };

    return this.handleBehavior(this.handleOAuthCallbackBehavior, defaultResult);
  }

  async refreshTokens(): Promise<RefreshResult> {
    this.recordCall('refreshTokens', []);

    const defaultResult: RefreshResult = {
      tokens: {
        ...this.config.defaultTokens!,
        issuedAt: Date.now(),
      },
      user: this.config.defaultUser,
    };

    return this.handleBehavior(this.refreshTokensBehavior, defaultResult);
  }

  async getAccessToken(forceRefresh?: boolean): Promise<string> {
    this.recordCall('getAccessToken', [forceRefresh]);

    const defaultToken = this.config.defaultTokens?.accessToken ?? 'mock-access-token';

    return this.handleBehavior(this.getAccessTokenBehavior, defaultToken);
  }

  async respondToChallenge(
    type: string,
    response: Record<string, string>,
    session: string
  ): Promise<ChallengeResult> {
    this.recordCall('respondToChallenge', [type, response, session]);

    const defaultResult: ChallengeResult = {
      user: this.config.defaultUser!,
      tokens: this.config.defaultTokens!,
    };

    return this.handleBehavior(this.respondToChallengeBehavior, defaultResult);
  }
}

// Preset Configurations

/**
 * Creates a MockAuthProvider configured for successful operations
 */
export function createSuccessMockProvider(config?: MockAuthConfig): MockAuthProvider {
  return new MockAuthProvider(config);
}

/**
 * Creates a MockAuthProvider configured to fail with a specific error
 */
export function createFailingMockProvider(
  errorCode: AuthErrorCode,
  message: string,
  config?: MockAuthConfig
): MockAuthProvider {
  const provider = new MockAuthProvider(config);
  const error = createAuthError(errorCode, message);

  provider.setSignInBehavior({ shouldSucceed: false, error });
  provider.setSignOutBehavior({ shouldSucceed: false, error });
  provider.setRestoreSessionBehavior({ shouldSucceed: false, error });
  provider.setRefreshTokensBehavior({ shouldSucceed: false, error });
  provider.setGetAccessTokenBehavior({ shouldSucceed: false, error });
  provider.setGetOAuthSignInUrlBehavior({ shouldSucceed: false, error });
  provider.setHandleOAuthCallbackBehavior({ shouldSucceed: false, error });
  provider.setRespondToChallengeBehavior({ shouldSucceed: false, error });

  return provider;
}

/**
 * Creates a MockAuthProvider configured to return MFA challenge on sign-in
 */
export function createMFAChallengeMockProvider(config?: MockAuthConfig): MockAuthProvider {
  const provider = new MockAuthProvider(config);

  provider.setSignInBehavior({
    shouldSucceed: true,
    challenge: createMockChallenge('MFA'),
  });

  return provider;
}

/**
 * Creates a MockAuthProvider configured to return new password challenge on sign-in
 */
export function createNewPasswordChallengeMockProvider(config?: MockAuthConfig): MockAuthProvider {
  const provider = new MockAuthProvider(config);

  provider.setSignInBehavior({
    shouldSucceed: true,
    challenge: createMockChallenge('NEW_PASSWORD'),
  });

  return provider;
}

/**
 * Creates a MockAuthProvider with no stored session (for testing unauthenticated state)
 */
export function createUnauthenticatedMockProvider(config?: MockAuthConfig): MockAuthProvider {
  const provider = new MockAuthProvider(config);

  provider.setRestoreSessionBehavior({
    shouldSucceed: true,
    response: null,
  });

  return provider;
}
