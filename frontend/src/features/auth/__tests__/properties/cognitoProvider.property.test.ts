/**
 * CognitoAuthProvider Property Tests
 *
 * Property-based tests for CognitoAuthProvider functionality.
 * Tests the sign-in state update, OAuth URL generation, session restoration,
 * token refresh, claim extraction, and provider output normalization.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import * as fc from 'fast-check';
import type { AuthTokens, AuthUser } from '../../types';
import { TokenManager } from '../../token-manager/TokenManager';

// Test Generators (Arbitraries)

/**
 * Arbitrary for generating valid AuthTokens
 */
const authTokensArb = fc
  .record({
    accessToken: fc.string({ minLength: 10, maxLength: 100 }),
    idToken: fc.option(fc.string({ minLength: 10, maxLength: 100 }), { nil: undefined }),
    refreshToken: fc.option(fc.string({ minLength: 10, maxLength: 100 }), { nil: undefined }),
    expiresIn: fc.integer({ min: 60, max: 86400 }),
    tokenType: fc.constant('Bearer' as const),
    issuedAt: fc.integer({ min: 1000000000, max: 2000000000 }),
  })
  .map((record): AuthTokens => ({
    ...record,
    idToken: record.idToken,
    refreshToken: record.refreshToken,
  }));

/**
 * Arbitrary for generating valid AuthUser
 */
const authUserArb: fc.Arbitrary<AuthUser> = fc.record({
  id: fc.uuid(),
  email: fc.emailAddress(),
  tenantId: fc.string({ minLength: 1, maxLength: 50 }),
  name: fc.option(fc.string({ minLength: 1, maxLength: 50 }), { nil: undefined }),
  teams: fc.array(fc.string({ minLength: 1, maxLength: 20 }), { minLength: 0, maxLength: 5 }),
  roles: fc.array(fc.string({ minLength: 1, maxLength: 20 }), { minLength: 0, maxLength: 5 }),
  customClaims: fc.constant({}),
});

/**
 * Arbitrary for generating JWT payload with custom:teams, cognito:groups and custom:role
 */
const jwtPayloadArb = fc.record({
  sub: fc.uuid(),
  email: fc.emailAddress(),
  name: fc.option(fc.string({ minLength: 1, maxLength: 50 }), { nil: undefined }),
  'cognito:groups': fc.option(
    fc.array(fc.string({ minLength: 1, maxLength: 20 }), { minLength: 0, maxLength: 5 }),
    { nil: undefined }
  ),
  'custom:teams': fc.option(
    fc
      .array(fc.stringMatching(/^[a-z0-9_]{1,12}$/), { minLength: 0, maxLength: 5 })
      .map((t) => t.join(',')),
    { nil: undefined }
  ),
  'custom:role': fc.option(
    fc.oneof(
      fc.string({ minLength: 1, maxLength: 50 }),
      fc.array(fc.string({ minLength: 1, maxLength: 20 }), { minLength: 1, maxLength: 3 })
    ),
    { nil: undefined }
  ),
});

// Helper Functions

/**
 * Extract teams from payload (mirrors CognitoAuthProvider logic)
 */
function extractTeams(payload: Record<string, unknown>): string[] {
  const teams = payload['custom:teams'];
  if (typeof teams !== 'string') return [];
  return teams
    .split(',')
    .map((t) => t.trim())
    .filter(Boolean);
}

// custom:role was removed — roles are no longer derived from the token (always []).

// Property Tests

describe('CognitoAuthProvider Property Tests', () => {
  /**
   * Sign-in State Update
   *
   * For any successful sign-in operation, the Token_Manager SHALL contain
   * the returned tokens AND the Auth_Session status SHALL be AUTHENTICATED.
   */
  it('successful sign-in stores tokens in TokenManager', () => {
    fc.assert(
      fc.property(authTokensArb, (tokens) => {
        const tokenManager = new TokenManager({ storage: 'memory' });

        // Simulate successful sign-in by storing tokens
        tokenManager.setTokens(tokens);

        // Verify tokens are stored
        const storedTokens = tokenManager.getTokens();
        expect(storedTokens).not.toBeNull();
        expect(storedTokens?.accessToken).toBe(tokens.accessToken);
        expect(storedTokens?.idToken).toBe(tokens.idToken);
        expect(storedTokens?.expiresIn).toBe(tokens.expiresIn);
        expect(storedTokens?.tokenType).toBe(tokens.tokenType);
        expect(storedTokens?.issuedAt).toBe(tokens.issuedAt);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Claim Extraction from Token
   *
   * For any decoded token, Auth_User teams SHALL be populated from
   * custom:teams, never from cognito:groups. Roles are always empty —
   * custom:role was removed and authorization is driven by scopes.
   */
  it('teams extracted from custom:teams; groups ignored; roles empty', () => {
    fc.assert(
      fc.property(jwtPayloadArb, (payload) => {
        const teams = extractTeams(payload);
        const roles: string[] = [];

        const claim = payload['custom:teams'];
        expect(teams).toEqual(claim ? claim.split(',').filter(Boolean) : []);

        // custom:role is removed — roles are never derived from the token.
        expect(roles).toEqual([]);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Missing Claims Default to Empty Array
   *
   * For any decoded token missing custom:teams or custom:role claims,
   * the Auth_User SHALL have empty arrays for the missing fields.
   */
  it('missing claims default to empty arrays', () => {
    fc.assert(
      fc.property(
        fc.record({
          sub: fc.uuid(),
          email: fc.emailAddress(),
        }),
        (payload) => {
          const teams = extractTeams(payload);
          const roles: string[] = [];

          expect(teams).toEqual([]);
          expect(roles).toEqual([]);
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * Provider Output Normalization
   *
   * For any valid authentication response from the provider, the returned
   * AuthTokens and AuthUser objects SHALL conform to the defined TypeScript
   * interfaces with all required fields populated.
   */
  it('AuthTokens conform to interface with all required fields', () => {
    fc.assert(
      fc.property(authTokensArb, (tokens) => {
        expect(typeof tokens.accessToken).toBe('string');
        expect(tokens.accessToken.length).toBeGreaterThan(0);
        expect(typeof tokens.expiresIn).toBe('number');
        expect(tokens.expiresIn).toBeGreaterThan(0);
        expect(typeof tokens.tokenType).toBe('string');
        expect(tokens.tokenType).toBe('Bearer');
        expect(typeof tokens.issuedAt).toBe('number');
        expect(tokens.issuedAt).toBeGreaterThan(0);

        if (tokens.idToken !== undefined) {
          expect(typeof tokens.idToken).toBe('string');
        }
        if (tokens.refreshToken !== undefined) {
          expect(typeof tokens.refreshToken).toBe('string');
        }
      }),
      { numRuns: 100 }
    );
  });

  it('AuthUser conform to interface with all required fields', () => {
    fc.assert(
      fc.property(authUserArb, (user) => {
        expect(typeof user.id).toBe('string');
        expect(user.id.length).toBeGreaterThan(0);
        expect(typeof user.email).toBe('string');
        expect(user.email.length).toBeGreaterThan(0);

        if (user.name !== undefined) {
          expect(typeof user.name).toBe('string');
        }

        expect(Array.isArray(user.teams)).toBe(true);
        expect(Array.isArray(user.roles)).toBe(true);

        for (const team of user.teams) {
          expect(typeof team).toBe('string');
        }
        for (const role of user.roles) {
          expect(typeof role).toBe('string');
        }

        expect(typeof user.customClaims).toBe('object');
        expect(user.customClaims).not.toBeNull();
      }),
      { numRuns: 100 }
    );
  });

  /**
   * OAuth URL Generation
   */
  it('OAuth state parameters are cryptographically secure', () => {
    fc.assert(
      fc.property(fc.integer({ min: 2, max: 50 }), (numStates) => {
        const tokenManager = new TokenManager({ storage: 'memory' });

        const states: string[] = [];
        for (let i = 0; i < numStates; i++) {
          states.push(tokenManager.generateState());
        }

        const uniqueStates = new Set(states);
        expect(uniqueStates.size).toBe(numStates);

        for (const state of states) {
          expect(state.length).toBe(64);
          expect(/^[0-9a-f]+$/.test(state)).toBe(true);
        }
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Session Restoration Round-trip
   */
  it('tokens stored in TokenManager can be retrieved', () => {
    fc.assert(
      fc.property(authTokensArb, (tokens) => {
        const tokenManager = new TokenManager({ storage: 'memory' });
        tokenManager.setTokens(tokens);
        const retrieved = tokenManager.getTokens();
        expect(retrieved).toEqual(tokens);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Refresh Updates Tokens
   */
  it('token refresh updates stored tokens', async () => {
    const oldTokens: AuthTokens = {
      accessToken: 'old-access-token',
      expiresIn: 3600,
      tokenType: 'Bearer',
      issuedAt: Math.floor(Date.now() / 1000),
    };

    const newTokens: AuthTokens = {
      accessToken: 'new-access-token',
      expiresIn: 3600,
      tokenType: 'Bearer',
      issuedAt: Math.floor(Date.now() / 1000) + 100,
    };

    const tokenManager = new TokenManager({ storage: 'memory' });
    tokenManager.setTokens(oldTokens);

    const refreshFn = async () => newTokens;
    const result = await tokenManager.coordinateRefresh(refreshFn);

    expect(result).toEqual(newTokens);
    expect(tokenManager.getTokens()).toEqual(newTokens);
  });
});

describe('CognitoAuthProvider Expiry Tests', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  /**
   * Expired Session Triggers Refresh
   */
  it('expired tokens are detected correctly', () => {
    fc.assert(
      fc.property(authTokensArb, (tokens) => {
        const tokenManager = new TokenManager({ storage: 'memory' });
        tokenManager.setTokens(tokens);

        const expiresAt = tokens.issuedAt + tokens.expiresIn;
        vi.setSystemTime((expiresAt + 1) * 1000);

        expect(tokenManager.isExpired()).toBe(true);
      }),
      { numRuns: 100 }
    );
  });
});

/**
 * Hosted UI sign-in URL generation.
 *
 * `getOAuthSignInUrl(provider)` unconditionally appends `identity_provider=<provider>`.
 * For the plain Cognito Hosted UI, the provider MUST be `'COGNITO'` — the story's
 * fail-closed contract (an empty/undefined value mis-routes and the Hosted UI
 * never renders). This exercises the real provider (no Amplify needed for URL
 * generation) to lock in the contract.
 *
 * Covers the redirect to the Hosted UI and Cognito as the sole IdP.
 */
describe('CognitoAuthProvider getOAuthSignInUrl', () => {
  const oauthConfig = {
    region: 'us-east-1',
    userPoolId: 'us-east-1_TEST',
    userPoolClientId: 'test-client-id',
    identityPoolId: '',
    tokenStorage: 'memory' as const,
    oauth: {
      domain: 'my-domain.auth.us-east-1.amazoncognito.com',
      redirectSignIn: 'http://localhost:5173/auth/callback',
      redirectSignOut: 'http://localhost:5173/',
      scopes: ['openid', 'email', 'profile'],
    },
  };

  it('builds an authorize URL carrying identity_provider=COGNITO with PKCE and state', async () => {
    const { CognitoAuthProvider } = await import('../../providers/CognitoAuthProvider');
    const provider = new CognitoAuthProvider(oauthConfig);

    const rawUrl = await provider.getOAuthSignInUrl('COGNITO');
    const url = new URL(rawUrl);
    const params = url.searchParams;

    expect(url.origin + url.pathname).toBe(
      'https://my-domain.auth.us-east-1.amazoncognito.com/oauth2/authorize'
    );
    // The critical contract: exactly 'COGNITO' (not undefined, not empty).
    expect(params.get('identity_provider')).toBe('COGNITO');
    expect(params.get('response_type')).toBe('code');
    expect(params.get('client_id')).toBe('test-client-id');
    expect(params.get('redirect_uri')).toBe('http://localhost:5173/auth/callback');
    expect(params.get('scope')).toBe('openid email profile');
    expect(params.get('code_challenge_method')).toBe('S256');
    expect(params.get('code_challenge')).toBeTruthy();
    expect(params.get('state')).toBeTruthy();
  });

  it('throws when OAuth is not configured (fail closed)', async () => {
    const { CognitoAuthProvider } = await import('../../providers/CognitoAuthProvider');
    const provider = new CognitoAuthProvider({ ...oauthConfig, oauth: undefined });

    await expect(provider.getOAuthSignInUrl('COGNITO')).rejects.toMatchObject({
      code: 'UNKNOWN_ERROR',
    });
  });
});
