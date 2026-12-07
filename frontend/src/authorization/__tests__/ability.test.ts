/**
 * Ability Factory Tests
 *
 * Property-based tests for the CASL ability factory.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { createAbilityFor, createEmptyAbility, detectSubjectType } from '../ability';
import { Actions, Subjects, Roles } from '../constants';
import type { Role } from '../constants';
import { createUser, createPersona, createAsset } from './fixtures';

describe('Ability Factory', () => {
  /**
   * Empty Ability for Unauthenticated Users
   *
   * For any call to createAbilityFor(null), the returned ability SHALL have
   * zero rules and ability.can(action, subject) SHALL return false for all
   * action/subject combinations.
   */
  describe('Empty Ability for Unauthenticated Users', () => {
    it('returns empty ability for null user', () => {
      const ability = createAbilityFor(null);
      expect(ability.rules).toHaveLength(0);
    });

    it('denies all actions for null user', () => {
      fc.assert(
        fc.property(
          fc.constantFrom(...Object.values(Actions)),
          fc.constantFrom(...Object.values(Subjects)),
          (action, subject) => {
            const ability = createAbilityFor(null);
            return ability.cannot(action, subject);
          }
        )
      );
    });

    it('returns empty ability for user without tenantId', () => {
      const userWithoutTenant = createUser({ tenantId: '' });
      const ability = createAbilityFor(userWithoutTenant);
      expect(ability.rules).toHaveLength(0);
    });
  });

  /**
   * Tenant Isolation
   *
   * For any user with tenantId T1 and any resource with tenantId T2 where T1 != T2,
   * ability.can(action, resource) SHALL return false for all actions.
   */
  describe('Tenant Isolation', () => {
    it('denies access to resources from different tenant', () => {
      fc.assert(
        fc.property(
          fc.constantFrom(...Object.values(Actions)),
          fc.constantFrom(Roles.VIEWER, Roles.EDITOR, Roles.PUBLISHER, Roles.ADMIN),
          (action, role) => {
            const user = createUser({ tenantId: 'tenant-1', roles: [role] });
            const asset = createAsset({ tenantId: 'tenant-2' });
            const ability = createAbilityFor(user);

            // Should deny access to asset from different tenant
            return ability.cannot(action, asset);
          }
        )
      );
    });
  });

  /**
   * Role Hierarchy Ordering
   *
   * For any two roles R1 and R2, if RoleHierarchy[R1] > RoleHierarchy[R2],
   * then R1 is considered a higher privilege role than R2.
   */
  describe('Role Hierarchy Ordering', () => {
    it('higher roles have more permissions than lower roles', () => {
      const roleOrder: Role[] = [Roles.VIEWER, Roles.EDITOR, Roles.PUBLISHER, Roles.ADMIN];

      for (let i = 0; i < roleOrder.length - 1; i++) {
        const lowerRole = roleOrder[i];
        const higherRole = roleOrder[i + 1];

        const lowerUser = createUser({ roles: [lowerRole] });
        const higherUser = createUser({ roles: [higherRole] });

        const lowerAbility = createAbilityFor(lowerUser);
        const higherAbility = createAbilityFor(higherUser);

        // Higher role should have at least as many rules
        expect(higherAbility.rules.length).toBeGreaterThanOrEqual(lowerAbility.rules.length);
      }
    });
  });

  /**
   * Subject Type Detection Consistency
   *
   * For any object with __typename S, detectSubjectType(object) SHALL return S.
   * For any string S, detectSubjectType(S) SHALL return S.
   */
  describe('Subject Type Detection Consistency', () => {
    it('returns __typename from objects', () => {
      fc.assert(
        fc.property(
          fc.constantFrom(...Object.values(Subjects).filter((s) => s !== 'all')),
          (typename) => {
            const obj = { __typename: typename, id: '1', tenantId: 't1' };
            return detectSubjectType(obj) === typename;
          }
        )
      );
    });

    it('returns string subjects directly', () => {
      fc.assert(
        fc.property(fc.constantFrom(...Object.values(Subjects)), (subject) => {
          return detectSubjectType(subject) === subject;
        })
      );
    });
  });

  /**
   * Cannot Rules Override Can Rules
   *
   * For any scenario where both a can rule and a cannot rule match,
   * the cannot rule SHALL take precedence.
   */
  describe('Cannot Rules Override Can Rules', () => {
    it('processing status blocks modifications even for admin', () => {
      const admin = createPersona(Roles.ADMIN);
      const processingAsset = createAsset({ status: 'processing' });
      const ability = createAbilityFor(admin);

      // Admin can normally update assets
      expect(ability.can(Actions.UPDATE, Subjects.ASSET)).toBe(true);

      // But cannot update processing assets
      expect(ability.can(Actions.UPDATE, processingAsset)).toBe(false);
      expect(ability.can(Actions.DELETE, processingAsset)).toBe(false);
    });
  });

  /**
   * Processing Status Blocks Modifications
   *
   * For any asset with status processing and any user (including admin),
   * ability.can(update, asset) and ability.can(delete, asset) SHALL return false.
   */
  describe('Processing Status Blocks Modifications', () => {
    it('blocks update and delete for all roles on processing assets', () => {
      fc.assert(
        fc.property(
          fc.constantFrom(
            Roles.VIEWER,
            Roles.EDITOR,
            Roles.PUBLISHER,
            Roles.ADMIN,
            Roles.TENANT_ADMIN
          ),
          (role) => {
            const user = createUser({ roles: [role] });
            const processingAsset = createAsset({ status: 'processing' });
            const ability = createAbilityFor(user);

            return (
              ability.cannot(Actions.UPDATE, processingAsset) &&
              ability.cannot(Actions.DELETE, processingAsset)
            );
          }
        )
      );
    });
  });

  /**
   * Tenant-Scoped Update Grants
   *
   * Grants are permission-set driven and tenant-wide (not owner-gated). For any
   * user U with the `assets:update` scope, ability.can(update, R) SHALL return
   * true for every asset R in U's tenant (unless blocked by a status restriction),
   * regardless of R.ownerId.
   */
  describe('Tenant-Scoped Update Grants', () => {
    it('editors can update assets they own', () => {
      const editor = createPersona(Roles.EDITOR, { userId: 'editor-1' });
      const ownAsset = createAsset({ ownerId: 'editor-1', status: 'active' });
      const ability = createAbilityFor(editor);

      expect(ability.can(Actions.UPDATE, ownAsset)).toBe(true);
    });

    it('editors can update assets owned by others in the same tenant', () => {
      const editor = createPersona(Roles.EDITOR, { userId: 'editor-1' });
      const otherAsset = createAsset({ ownerId: 'other-user', status: 'active' });
      const ability = createAbilityFor(editor);

      expect(ability.can(Actions.UPDATE, otherAsset)).toBe(true);
    });
  });

  /**
   * createEmptyAbility helper
   */
  describe('createEmptyAbility', () => {
    it('creates ability with no rules', () => {
      const ability = createEmptyAbility();
      expect(ability.rules).toHaveLength(0);
    });

    it('denies all permissions', () => {
      const ability = createEmptyAbility();
      expect(ability.can(Actions.READ, Subjects.ASSET)).toBe(false);
      expect(ability.can(Actions.MANAGE, Subjects.ALL)).toBe(false);
    });
  });
});
