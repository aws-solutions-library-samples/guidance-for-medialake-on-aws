import { describe, expect, it } from 'vitest';
import { CognitoAuthProvider } from '../providers/CognitoAuthProvider';
import type { AuthUser } from '../types';

function token(payload: Record<string, unknown>): string {
  return [
    btoa(JSON.stringify({ alg: 'none', typ: 'JWT' })),
    btoa(JSON.stringify(payload)),
    btoa('signature'),
  ].join('.');
}

function extractUser(idPayload: Record<string, unknown>, accessPayload: Record<string, unknown>) {
  const provider = new CognitoAuthProvider({
    region: 'us-east-1',
    userPoolId: 'us-east-1_test',
    userPoolClientId: 'client',
    identityPoolId: 'us-east-1:identity',
    tokenStorage: 'memory',
  });
  return (
    provider as unknown as {
      extractUserFromTokens: (idToken: string, accessToken: string) => AuthUser;
    }
  ).extractUserFromTokens(token(idPayload), token(accessPayload));
}

describe('CognitoAuthProvider user mapping', () => {
  it('takes identity fields only from the ID token and authorization only from access', () => {
    const user = extractUser(
      {
        sub: 'id-user',
        email: 'id@example.com',
        name: 'ID Name',
        'custom:tenant_id': 'id-tenant',
        'custom:permissions': ['ignored:id'],
        'cognito:groups': ['ignored-id-group'],
        'custom:teams': 'ignored_id_team',
      },
      {
        sub: 'access-user',
        email: 'access@example.com',
        name: 'Access Name',
        'custom:tenant_id': 'access-tenant',
        'custom:permissions': ['assets:read'],
        // Cognito groups are pool-wide names and never team membership.
        'cognito:groups': ['Admins'],
        'custom:teams': 'team_a,team_b',
      }
    );

    expect(user).toMatchObject({
      id: 'id-user',
      email: 'id@example.com',
      name: 'ID Name',
      tenantId: 'id-tenant',
      teams: ['team_a', 'team_b'],
    });
    expect(user.customClaims['custom:permissions']).toEqual(['assets:read']);
    expect(user.customClaims['custom:tenant_id']).toBe('access-tenant');
  });

  it.each([undefined, '', '   ', null, 0, false, [], {}])(
    'maps an absent, empty, or non-string tenant claim (%s) to empty',
    (tenantId) => {
      expect(
        extractUser(
          { sub: 'id-user', email: 'id@example.com', 'custom:tenant_id': tenantId },
          { 'custom:tenant_id': 'access-tenant' }
        ).tenantId
      ).toBe('');
    }
  );
});
