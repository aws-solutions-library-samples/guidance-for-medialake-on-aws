/**
 * Permission Rules Tests
 *
 * Tests for individual rule modules and their interactions.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { createAbilityFor } from '../ability';
import { Actions, Subjects, Roles } from '../constants';
import { asSubject } from '../hooks/useCollectionPermissions';
import {
  createPersona,
  createAsset,
  createCollection,
  createUserInstance,
  users,
  assets,
  collections,
  workflows,
} from './fixtures';

describe('Asset Rules', () => {
  describe('Viewer permissions', () => {
    it('viewers can read assets in their tenant', () => {
      const ability = createAbilityFor(users.viewer);
      expect(ability.can(Actions.READ, Subjects.ASSET)).toBe(true);
      expect(ability.can(Actions.DOWNLOAD, Subjects.ASSET)).toBe(true);
    });

    it('viewers cannot create or update assets', () => {
      const ability = createAbilityFor(users.viewer);
      expect(ability.can(Actions.CREATE, Subjects.ASSET)).toBe(false);
      expect(ability.can(Actions.UPDATE, Subjects.ASSET)).toBe(false);
    });
  });

  describe('Editor permissions', () => {
    it('editors can create assets', () => {
      const ability = createAbilityFor(users.editor);
      expect(ability.can(Actions.CREATE, Subjects.ASSET)).toBe(true);
    });

    it('editors can update their own assets', () => {
      const ability = createAbilityFor(users.editor);
      const ownAsset = createAsset({ ownerId: 'editor-1' });
      expect(ability.can(Actions.UPDATE, ownAsset)).toBe(true);
    });

    it('editors can update assets owned by others in the same tenant', () => {
      // Grants are tenant-wide (scope-based), not owner-gated: an editor with
      // the assets:update scope can update any asset within their tenant.
      const ability = createAbilityFor(users.editor);
      const otherAsset = createAsset({ ownerId: 'other-user' });
      expect(ability.can(Actions.UPDATE, otherAsset)).toBe(true);
    });
  });

  describe('Publisher permissions', () => {
    it('publishers can update any asset', () => {
      const ability = createAbilityFor(users.publisher);
      expect(ability.can(Actions.UPDATE, Subjects.ASSET)).toBe(true);
    });

    it('publishers can publish ready assets', () => {
      const ability = createAbilityFor(users.publisher);
      expect(ability.can(Actions.PUBLISH, assets.ready)).toBe(true);
    });

    it('publishers cannot publish draft assets', () => {
      const ability = createAbilityFor(users.publisher);
      expect(ability.can(Actions.PUBLISH, assets.draft)).toBe(false);
    });

    it('publishers cannot publish error assets', () => {
      const ability = createAbilityFor(users.publisher);
      expect(ability.can(Actions.PUBLISH, assets.error)).toBe(false);
    });
  });

  describe('Admin permissions', () => {
    it('admins can manage all assets', () => {
      const ability = createAbilityFor(users.admin);
      expect(ability.can(Actions.MANAGE, Subjects.ASSET)).toBe(true);
    });

    it('admins cannot delete published assets (restriction enforced for all non-super-admins)', () => {
      // The published-delete guard applies to everyone except platform
      // super-admins (the `*:*` wildcard bypasses restriction rules).
      const ability = createAbilityFor(users.admin);
      expect(ability.can(Actions.DELETE, assets.published)).toBe(false);
    });

    it('platform admins can delete published assets (manage-all bypass)', () => {
      const ability = createAbilityFor(users.platformAdmin);
      expect(ability.can(Actions.DELETE, assets.published)).toBe(true);
    });
  });

  describe('Status restrictions', () => {
    it('no one can update processing assets', () => {
      fc.assert(
        fc.property(
          fc.constantFrom(users.viewer, users.editor, users.publisher, users.admin),
          (user) => {
            const ability = createAbilityFor(user);
            return ability.cannot(Actions.UPDATE, assets.processing);
          }
        )
      );
    });

    it('non-admins cannot delete published assets', () => {
      fc.assert(
        fc.property(fc.constantFrom(users.viewer, users.editor, users.publisher), (user) => {
          const ability = createAbilityFor(user);
          return ability.cannot(Actions.DELETE, assets.published);
        })
      );
    });
  });
});

describe('Collection Rules', () => {
  // The editor persona holds every collection scope, so what a test sees is the instance
  // restriction (myPermission), not a missing grant.
  const editor = () => createAbilityFor(createPersona(Roles.EDITOR, { userId: 'user-1' }));

  describe('Reading', () => {
    it('any level that the API returned can be read', () => {
      const ability = createAbilityFor(users.viewer);
      expect(ability.can(Actions.READ, collections.asViewer)).toBe(true);
    });
  });

  describe('Update follows the level, not a visibility field', () => {
    it('a viewer or contributor cannot update, even with a collections:update scope', () => {
      const ability = editor();
      expect(ability.can(Actions.UPDATE, collections.asViewer)).toBe(false);
      expect(ability.can(Actions.UPDATE, collections.asContributor)).toBe(false);
    });

    it('an editor, admin or owner can update', () => {
      const ability = editor();
      expect(ability.can(Actions.UPDATE, collections.asEditor)).toBe(true);
      expect(ability.can(Actions.UPDATE, collections.asAdmin)).toBe(true);
      expect(ability.can(Actions.UPDATE, collections.owned)).toBe(true);
    });

    it('fails closed when the instance carries no level', () => {
      const ability = editor();
      const unknown = { ...createCollection(), myLevel: undefined } as never;
      expect(ability.can(Actions.UPDATE, unknown)).toBe(false);
    });
  });

  describe('Delete follows canDelete, never the level', () => {
    it('an admin level without canDelete cannot delete', () => {
      expect(editor().can(Actions.DELETE, collections.asAdmin)).toBe(false);
    });

    it('an owner with canDelete can', () => {
      expect(editor().can(Actions.DELETE, collections.owned)).toBe(true);
    });
  });

  describe('Sub-resources', () => {
    const as = (collection: typeof collections.owned, subject: Parameters<typeof asSubject>[1]) =>
      asSubject(collection, subject) as never;

    it('a viewer cannot add or remove items; a contributor can', () => {
      const ability = editor();
      expect(ability.can(Actions.ADD, as(collections.asViewer, Subjects.COLLECTION_ITEM))).toBe(
        false
      );
      expect(
        ability.can(Actions.ADD, as(collections.asContributor, Subjects.COLLECTION_ITEM))
      ).toBe(true);
      expect(
        ability.can(Actions.REMOVE, as(collections.asContributor, Subjects.COLLECTION_ITEM))
      ).toBe(true);
    });

    it('a contributor cannot write rules; an editor can', () => {
      const ability = editor();
      expect(
        ability.can(Actions.WRITE, as(collections.asContributor, Subjects.COLLECTION_RULE))
      ).toBe(false);
      expect(ability.can(Actions.WRITE, as(collections.asEditor, Subjects.COLLECTION_RULE))).toBe(
        true
      );
    });

    it('an editor cannot manage grants; an admin can', () => {
      const ability = editor();
      expect(ability.can(Actions.ADD, as(collections.asEditor, Subjects.COLLECTION_GRANT))).toBe(
        false
      );
      expect(ability.can(Actions.ADD, as(collections.asAdmin, Subjects.COLLECTION_GRANT))).toBe(
        true
      );
      expect(ability.can(Actions.REMOVE, as(collections.asAdmin, Subjects.COLLECTION_GRANT))).toBe(
        true
      );
    });

    it('a viewer persona without grant scopes cannot manage grants at any level', () => {
      const ability = createAbilityFor(users.viewer);
      expect(ability.can(Actions.ADD, as(collections.owned, Subjects.COLLECTION_GRANT))).toBe(
        false
      );
    });
  });
});

describe('Workflow Rules', () => {
  describe('Scope-based access', () => {
    it('users with pipelines:read scope can read workflows', () => {
      const ability = createAbilityFor(users.withWorkflowScope);
      expect(ability.can(Actions.READ, Subjects.WORKFLOW)).toBe(true);
    });

    it('all users can read template workflows', () => {
      const ability = createAbilityFor(users.viewer);
      expect(ability.can(Actions.READ, workflows.template)).toBe(true);
    });
  });

  describe('Execute restrictions', () => {
    it('publishers can execute active workflows', () => {
      const ability = createAbilityFor(users.publisher);
      expect(ability.can(Actions.EXECUTE, workflows.active)).toBe(true);
    });

    it('no one can execute archived workflows', () => {
      fc.assert(
        fc.property(fc.constantFrom(users.publisher, users.admin, users.tenantAdmin), (user) => {
          const ability = createAbilityFor(user);
          return ability.cannot(Actions.EXECUTE, workflows.archived);
        })
      );
    });

    it('no one can execute draft workflows', () => {
      fc.assert(
        fc.property(fc.constantFrom(users.publisher, users.admin, users.tenantAdmin), (user) => {
          const ability = createAbilityFor(user);
          return ability.cannot(Actions.EXECUTE, workflows.draft);
        })
      );
    });
  });

  describe('Template restrictions', () => {
    it('active template workflows cannot be deleted by non-super-admins (active-status guard)', () => {
      // Templates default to ACTIVE status, and active workflows cannot be
      // deleted (status restriction). Modification is otherwise scope-driven —
      // there is no template-specific guard in the implemented model.
      fc.assert(
        fc.property(fc.constantFrom(users.viewer, users.editor, users.publisher), (user) => {
          const ability = createAbilityFor(user);
          return ability.cannot(Actions.DELETE, workflows.template);
        })
      );
    });

    it('admins can modify template workflows', () => {
      const ability = createAbilityFor(users.admin);
      expect(ability.can(Actions.UPDATE, workflows.template)).toBe(true);
    });
  });
});

describe('User Rules', () => {
  /**
   * Self-Modification Restrictions
   *
   * For any user U attempting to modify their own roles,
   * ability.can(update, userInstance, roles) SHALL return false.
   */
  describe('Self-Modification Restrictions', () => {
    it('users cannot update their own roles', () => {
      fc.assert(
        fc.property(
          fc.constantFrom(users.viewer, users.editor, users.admin, users.tenantAdmin),
          (user) => {
            const ability = createAbilityFor(user);
            const selfInstance = createUserInstance({
              userId: user.userId,
              id: user.userId,
            });
            return ability.cannot(Actions.UPDATE, selfInstance, 'roles');
          }
        )
      );
    });
  });

  /**
   * Admin Self-Protection
   *
   * For any admin user U, ability.can(suspend, selfUserInstance) and
   * ability.can(delete, selfUserInstance) SHALL return false.
   */
  describe('Admin Self-Protection', () => {
    it('admins cannot suspend themselves', () => {
      const admin = users.admin;
      const ability = createAbilityFor(admin);
      const selfInstance = createUserInstance({
        userId: admin.userId,
        id: admin.userId,
      });
      expect(ability.can(Actions.SUSPEND, selfInstance)).toBe(false);
    });

    it('admins cannot delete themselves', () => {
      const admin = users.admin;
      const ability = createAbilityFor(admin);
      const selfInstance = createUserInstance({
        userId: admin.userId,
        id: admin.userId,
      });
      expect(ability.can(Actions.DELETE, selfInstance)).toBe(false);
    });

    it('tenant admins cannot delete themselves', () => {
      const tenantAdmin = users.tenantAdmin;
      const ability = createAbilityFor(tenantAdmin);
      const selfInstance = createUserInstance({
        userId: tenantAdmin.userId,
        id: tenantAdmin.userId,
      });
      expect(ability.can(Actions.DELETE, selfInstance)).toBe(false);
    });
  });

  describe('Self-management', () => {
    it('all users can read their own profile', () => {
      fc.assert(
        fc.property(fc.constantFrom(users.viewer, users.editor, users.admin), (user) => {
          const ability = createAbilityFor(user);
          const selfInstance = createUserInstance({
            userId: user.userId,
            id: user.userId,
          });
          return ability.can(Actions.READ, selfInstance);
        })
      );
    });

    it('all users can update their own profile', () => {
      fc.assert(
        fc.property(fc.constantFrom(users.viewer, users.editor, users.admin), (user) => {
          const ability = createAbilityFor(user);
          const selfInstance = createUserInstance({
            userId: user.userId,
            id: user.userId,
          });
          return ability.can(Actions.UPDATE, selfInstance);
        })
      );
    });
  });

  describe('Admin user management', () => {
    it('admins can invite users', () => {
      const ability = createAbilityFor(users.admin);
      expect(ability.can(Actions.INVITE, Subjects.USER)).toBe(true);
    });

    it('admins can suspend other users', () => {
      const ability = createAbilityFor(users.admin);
      const otherUser = createUserInstance({ userId: 'other-user', id: 'other-user' });
      expect(ability.can(Actions.SUSPEND, otherUser)).toBe(true);
    });

    it('tenant admins can delete users', () => {
      const ability = createAbilityFor(users.tenantAdmin);
      const otherUser = createUserInstance({ userId: 'other-user', id: 'other-user' });
      expect(ability.can(Actions.DELETE, otherUser)).toBe(true);
    });
  });
});

describe('System Rules', () => {
  describe('Tenant settings', () => {
    it('admins can read tenant settings', () => {
      const ability = createAbilityFor(users.admin);
      expect(ability.can(Actions.READ, Subjects.TENANT)).toBe(true);
      expect(ability.can(Actions.READ, Subjects.SETTING)).toBe(true);
    });

    it('tenant admins can manage tenant settings', () => {
      const ability = createAbilityFor(users.tenantAdmin);
      expect(ability.can(Actions.MANAGE, Subjects.TENANT)).toBe(true);
      expect(ability.can(Actions.CONFIGURE, Subjects.TENANT)).toBe(true);
    });
  });

  describe('Audit logs', () => {
    it('admins can read audit logs', () => {
      const ability = createAbilityFor(users.admin);
      expect(ability.can(Actions.READ, Subjects.AUDIT_LOG)).toBe(true);
      expect(ability.can(Actions.VIEW_AUDIT, Subjects.AUDIT_LOG)).toBe(true);
    });

    it('tenant admins can export audit logs', () => {
      const ability = createAbilityFor(users.tenantAdmin);
      expect(ability.can(Actions.EXPORT, Subjects.AUDIT_LOG)).toBe(true);
    });
  });

  describe('Platform admin', () => {
    it('platform admins can manage everything', () => {
      const ability = createAbilityFor(users.platformAdmin);
      expect(ability.can(Actions.MANAGE, Subjects.ALL)).toBe(true);
    });

    it('platform admins (holding platform.*) can manage the platform plane', () => {
      const ability = createAbilityFor(users.platformAdmin);
      expect(ability.can(Actions.MANAGE, Subjects.PLATFORM)).toBe(true);
      expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_TENANT)).toBe(true);
      expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_MEMBER)).toBe(true);
    });
  });

  /**
   * The platform carve-out. A tenant super-admin holding
   * ONLY the tenant wildcard `*:*` manages the whole tenant plane but is denied
   * every platform-plane affordance. Mirrors the backend `permission_granted`
   * (a bare `*` resource never satisfies a `platform.*` requirement).
   */
  describe('Platform carve-out (tenant `*:*` ≠ platform)', () => {
    it('tenant `*:*` grants manage on all tenant-plane subjects', () => {
      const ability = createAbilityFor(users.tenantSuperAdmin);
      expect(ability.can(Actions.MANAGE, Subjects.ALL)).toBe(true);
      expect(ability.can(Actions.MANAGE, Subjects.ASSET)).toBe(true);
      expect(ability.can(Actions.MANAGE, Subjects.TENANT)).toBe(true);
    });

    it('tenant `*:*` grants NO platform-plane capability', () => {
      const ability = createAbilityFor(users.tenantSuperAdmin);
      expect(ability.can(Actions.MANAGE, Subjects.PLATFORM)).toBe(false);
      expect(ability.can(Actions.READ, Subjects.PLATFORM)).toBe(false);
      expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_TENANT)).toBe(false);
      expect(ability.can(Actions.READ, Subjects.PLATFORM_TENANT)).toBe(false);
      expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_MEMBER)).toBe(false);
    });

    it('the tenant RESOURCE subject `Tenant` is distinct from the platform plane', () => {
      // A tenant admin holding tenants:* manages the tenant resource but NOT the
      // platform tenants console (subject collision guard).
      const ability = createAbilityFor(users.tenantAdmin);
      expect(ability.can(Actions.MANAGE, Subjects.TENANT)).toBe(true);
      expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_TENANT)).toBe(false);
      expect(ability.can(Actions.MANAGE, Subjects.PLATFORM)).toBe(false);
    });
  });
});

describe('Tenant Isolation', () => {
  it('users cannot access assets from other tenants', () => {
    const ability = createAbilityFor(users.admin);
    expect(ability.can(Actions.READ, assets.otherTenant)).toBe(false);
    expect(ability.can(Actions.UPDATE, assets.otherTenant)).toBe(false);
    expect(ability.can(Actions.DELETE, assets.otherTenant)).toBe(false);
  });

  it('users cannot access collections from other tenants', () => {
    const ability = createAbilityFor(users.admin);
    expect(ability.can(Actions.READ, collections.otherTenant)).toBe(false);
  });

  it('users cannot access workflows from other tenants', () => {
    const ability = createAbilityFor(users.admin);
    expect(ability.can(Actions.READ, workflows.otherTenant)).toBe(false);
  });
});
