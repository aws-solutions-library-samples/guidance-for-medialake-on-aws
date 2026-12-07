/**
 * AuthUser Tenant Extraction Property Test
 *
 * **AuthUser Tenant Extraction**
 * For any decoded access token payload containing a `custom:tenant_id` claim value,
 * the AuthUser object SHALL have its `tenantId` field set to that exact claim value.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import type { AuthUser } from '../types';

// Helper Functions (mirrors CognitoAuthProvider private methods)

/**
 * Decode JWT payload — mirrors CognitoAuthProvider.decodeJwtPayload
 */
function decodeJwtPayload(token: string): Record<string, unknown> {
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
 * Extract AuthUser authz context — mirrors CognitoAuthProvider.extractUserFromTokens.
 * Authorization context (custom:tenant_id) is read from the access token; roles
 * are always empty (custom:role was removed).
 */
function extractUserFromIdToken(idToken: string): AuthUser {
  const payload = decodeJwtPayload(idToken);

  return {
    id: (payload.sub as string) || '',
    email: (payload.email as string) || '',
    tenantId: (payload['custom:tenant_id'] as string) || '',
    name: (payload.name as string) || (payload.preferred_username as string | undefined),
    teams: extractTeams(payload),
    roles: [],
    customClaims: extractCustomClaims(payload),
  };
}

function extractTeams(payload: Record<string, unknown>): string[] {
  const teams = payload['custom:teams'];
  return typeof teams === 'string' ? teams.split(',').filter(Boolean) : [];
}

function extractCustomClaims(payload: Record<string, unknown>): Record<string, unknown> {
  const standardClaims = [
    'sub',
    'email',
    'name',
    'preferred_username',
    'cognito:groups',
    'custom:tenant_id',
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

// JWT Encoding Helper

/**
 * Create a fake JWT token from a payload object.
 * Uses base64url encoding matching what CognitoAuthProvider.decodeJwtPayload expects.
 */
function createFakeJwt(payload: Record<string, unknown>): string {
  const header = btoa(JSON.stringify({ alg: 'RS256', typ: 'JWT' }));
  const body = btoa(JSON.stringify(payload));
  const signature = btoa('fake-signature');
  return `${header}.${body}.${signature}`;
}

// Generators

/**
 * Generator for tenant_id values — non-empty strings that are valid tenant identifiers.
 */
const tenantIdArb = fc
  .array(
    fc.constantFrom(
      ...'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_'.split('')
    ),
    { minLength: 1, maxLength: 64 }
  )
  .map((chars) => chars.join(''));

/**
 * Generator for a JWT payload containing custom:tenant_id.
 */
const jwtPayloadWithTenantArb = fc.record({
  sub: fc.uuid(),
  email: fc.emailAddress(),
  'custom:tenant_id': tenantIdArb,
  name: fc.option(fc.string({ minLength: 1, maxLength: 50 }), { nil: undefined }),
  'cognito:groups': fc.option(
    fc.array(fc.string({ minLength: 1, maxLength: 20 }), { minLength: 0, maxLength: 3 }),
    { nil: undefined }
  ),
});

// Property Tests

describe('AuthUser Tenant Extraction Property Tests', () => {
  /**
   * **AuthUser Tenant Extraction**
   *
   * For any decoded access token payload containing a `custom:tenant_id` claim value,
   * the AuthUser object SHALL have its `tenantId` field set to that exact claim value.
   */
  it('AuthUser.tenantId equals the custom:tenant_id claim from the token', () => {
    fc.assert(
      fc.property(jwtPayloadWithTenantArb, (payload) => {
        const jwt = createFakeJwt(payload);
        const authUser = extractUserFromIdToken(jwt);

        expect(authUser.tenantId).toBe(payload['custom:tenant_id']);
      }),
      { numRuns: 200 }
    );
  });

  /**
   * Supplementary: when custom:tenant_id is missing, tenantId defaults to empty string.
   */
  it('missing custom:tenant_id results in empty tenantId', () => {
    fc.assert(
      fc.property(
        fc.record({
          sub: fc.uuid(),
          email: fc.emailAddress(),
        }),
        (payload) => {
          const jwt = createFakeJwt(payload);
          const authUser = extractUserFromIdToken(jwt);

          expect(authUser.tenantId).toBe('');
        }
      ),
      { numRuns: 100 }
    );
  });
});
