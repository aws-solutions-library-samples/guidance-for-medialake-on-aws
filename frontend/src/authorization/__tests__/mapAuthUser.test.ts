/**
 * mapAuthUserToMediaLakeUser — Unit + Property-Based Tests
 *
 * Validates the AuthUser → MediaLakeUser mapper using fast-check
 * for property-based testing and vitest for unit tests.
 */

import { describe, it, expect, vi } from 'vitest';
import * as fc from 'fast-check';
import { mapAuthUserToMediaLakeUser } from '../mappers/mapAuthUser';
import { createAbilityFor } from '../ability';
import type { AuthUser } from '@/features/auth/types';

vi.mock('@/utils/logger');

/**
 * Arbitrary: generates a valid AuthUser with truthy id and email.
 */
const validAuthUserArb = fc.record({
  id: fc.string({ minLength: 1 }),
  email: fc.emailAddress(),
  tenantId: fc.string({ minLength: 1 }).filter((value) => value.trim().length > 0),
  name: fc.option(fc.string(), { nil: undefined }),
  teams: fc.array(fc.string()),
  roles: fc.array(fc.string()),
  customClaims: fc.dictionary(fc.string(), fc.oneof(fc.string(), fc.integer(), fc.boolean())),
}) as fc.Arbitrary<AuthUser>;

describe('mapAuthUserToMediaLakeUser', () => {
  /**
   * Fail-closed null mapping
   *
   * For any null, undefined, or AuthUser with falsy id/email,
   * mapAuthUserToMediaLakeUser returns null, and createAbilityFor(null)
   * produces an ability where can() returns false for all action-subject pairs.
   */
  describe('Fail-closed null mapping', () => {
    it('returns null for null input', () => {
      expect(mapAuthUserToMediaLakeUser(null)).toBeNull();
    });

    it('returns null for AuthUser with empty id', () => {
      const user: AuthUser = {
        id: '',
        email: 'test@example.com',
        tenantId: 'default',
        teams: [],
        roles: [],
        customClaims: {},
      };
      expect(mapAuthUserToMediaLakeUser(user)).toBeNull();
    });

    it('returns null for AuthUser with empty email', () => {
      const user: AuthUser = {
        id: 'user-1',
        email: '',
        tenantId: 'default',
        teams: [],
        roles: [],
        customClaims: {},
      };
      expect(mapAuthUserToMediaLakeUser(user)).toBeNull();
    });

    it('createAbilityFor(null) denies all action-subject pairs', () => {
      fc.assert(
        fc.property(
          fc.constantFrom('read', 'create', 'update', 'delete', 'manage'),
          fc.constantFrom('Asset', 'Collection', 'Workflow', 'User', 'Setting'),
          (action, subject) => {
            const ability = createAbilityFor(null);
            return !ability.can(action, subject);
          }
        )
      );
    });
  });

  /**
   * Mapper field preservation
   *
   * For any valid AuthUser, result has userId === authUser.id,
   * email === authUser.email.
   */
  describe('Mapper field preservation', () => {
    it('preserves id → userId and email for any valid AuthUser', () => {
      fc.assert(
        fc.property(validAuthUserArb, (authUser) => {
          const result = mapAuthUserToMediaLakeUser(authUser);
          if (!result) return false;
          return result.userId === authUser.id && result.email === authUser.email;
        })
      );
    });

    it('maps the AuthUser teams (custom:teams) to teams', () => {
      fc.assert(
        fc.property(validAuthUserArb, (authUser) => {
          const result = mapAuthUserToMediaLakeUser(authUser);
          if (!result) return false;
          const expectedTeams = authUser.teams ?? [];
          return (
            result.teams!.length === expectedTeams.length &&
            result.teams!.every((t, i) => t === expectedTeams[i])
          );
        })
      );
    });

    it('sets roles to empty array (deprecated)', () => {
      fc.assert(
        fc.property(validAuthUserArb, (authUser) => {
          const result = mapAuthUserToMediaLakeUser(authUser);
          if (!result) return false;
          return Array.isArray(result.roles) && result.roles!.length === 0;
        })
      );
    });
  });

  /**
   * Tenant ID extraction
   *
   * For any valid AuthUser, tenantId is the trimmed normalized AuthUser tenant.
   * Missing tenants fail closed even when stale access-token custom claims exist.
   */
  describe('Tenant ID extraction', () => {
    it('uses the normalized AuthUser tenant and ignores stale custom claims', () => {
      const user: AuthUser = {
        id: 'user-1',
        email: 'test@example.com',
        tenantId: ' tenant-current ',
        teams: [],
        roles: [],
        customClaims: { 'custom:tenant_id': 'tenant-stale' },
      };

      expect(mapAuthUserToMediaLakeUser(user)?.tenantId).toBe('tenant-current');
    });

    it.each(['', '   '])('fails closed when normalized tenant is blank: %j', (tenantId) => {
      const user: AuthUser = {
        id: 'user-1',
        email: 'test@example.com',
        tenantId,
        teams: [],
        roles: [],
        customClaims: { 'custom:tenant_id': 'tenant-stale' },
      };

      expect(mapAuthUserToMediaLakeUser(user)).toBeNull();
    });
  });

  /**
   * Scopes extraction
   *
   * For any valid AuthUser, scopes equals comma-separated trimmed non-empty
   * tokens from customClaims['custom:permissions'], or empty array.
   */
  describe('Scopes extraction', () => {
    it('parses comma-separated permissions into scopes array', () => {
      fc.assert(
        fc.property(
          validAuthUserArb,
          fc.array(
            fc.string({ minLength: 1 }).filter((s) => !s.includes(',') && s.trim().length > 0),
            { minLength: 1 }
          ),
          (authUser, scopeTokens) => {
            const permissionsStr = scopeTokens.join(',');
            const userWithPerms: AuthUser = {
              ...authUser,
              customClaims: { ...authUser.customClaims, 'custom:permissions': permissionsStr },
            };
            const result = mapAuthUserToMediaLakeUser(userWithPerms);
            if (!result) return false;
            const expected = scopeTokens.map((s) => s.trim()).filter(Boolean);
            return (
              result.scopes.length === expected.length &&
              result.scopes.every((s, i) => s === expected[i])
            );
          }
        )
      );
    });

    it('returns empty array when custom:permissions is missing', () => {
      const user: AuthUser = {
        id: 'user-1',
        email: 'test@example.com',
        tenantId: 'default',
        teams: [],
        roles: [],
        customClaims: {},
      };
      const result = mapAuthUserToMediaLakeUser(user);
      expect(result!.scopes).toEqual([]);
    });

    it('returns empty array when custom:permissions is empty string', () => {
      const user: AuthUser = {
        id: 'user-1',
        email: 'test@example.com',
        tenantId: 'default',
        teams: [],
        roles: [],
        customClaims: { 'custom:permissions': '' },
      };
      const result = mapAuthUserToMediaLakeUser(user);
      expect(result!.scopes).toEqual([]);
    });
  });

  /**
   * Mapper purity (no side effects)
   *
   * Calling mapAuthUserToMediaLakeUser does not mutate the input object.
   */
  describe('Mapper purity (no side effects)', () => {
    it('does not mutate the input AuthUser', () => {
      fc.assert(
        fc.property(validAuthUserArb, (authUser) => {
          const snapshot = JSON.parse(JSON.stringify(authUser));
          mapAuthUserToMediaLakeUser(authUser);
          return JSON.stringify(authUser) === JSON.stringify(snapshot);
        })
      );
    });
  });

  /**
   * Unit test cases covering specific edge cases.
   */
  describe('Unit test cases', () => {
    it('maps a fully valid AuthUser correctly', () => {
      const user: AuthUser = {
        id: 'user-123',
        email: 'alice@example.com',
        tenantId: 'tenant-abc',
        name: 'Alice',
        teams: ['team-a', 'team-b'],
        roles: ['editor', 'publisher'],
        customClaims: {
          'custom:tenant_id': 'tenant-abc',
          'custom:permissions': 'assets:read, workflows:write',
        },
      };
      const result = mapAuthUserToMediaLakeUser(user);
      expect(result).toEqual({
        userId: 'user-123',
        tenantId: 'tenant-abc',
        email: 'alice@example.com',
        scopes: ['assets:read', 'workflows:write'],
        teams: ['team-a', 'team-b'],
        roles: [],
      });
    });

    it('handles an empty teams array → empty teams', () => {
      const user: AuthUser = {
        id: 'user-1',
        email: 'test@example.com',
        tenantId: 'default',
        teams: [],
        roles: [],
        customClaims: {},
      };
      const result = mapAuthUserToMediaLakeUser(user);
      expect(result!.teams).toEqual([]);
    });

    it('ignores AuthUser roles entirely (deprecated)', () => {
      const user: AuthUser = {
        id: 'user-1',
        email: 'test@example.com',
        tenantId: 'default',
        teams: [],
        roles: ['admin', 'editor', 'platform_admin'],
        customClaims: {},
      };
      const result = mapAuthUserToMediaLakeUser(user);
      expect(result!.roles).toEqual([]);
    });
  });
});
