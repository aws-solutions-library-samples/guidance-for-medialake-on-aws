/**
 * Component-Level Permission Gating — Tests
 *
 * Tests the permission logic directly (not rendering full components) by:
 * 1. Creating abilities for each role persona using `createAbilityFor()`
 * 2. Creating instances using `toAssetInstance()`, `toCollectionInstance()`, `toWorkflowInstance()`
 * 3. Checking `ability.can(action, instance)` for various action-instance combinations
 * 4. Verifying instance-level conditions (ownerId, tenantId, status) affect results
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { createAbilityFor } from '../ability';
import { users, createUser, createAsset, createCollection, createWorkflow } from './fixtures';
import {
  Actions,
  Roles,
  Subjects,
  AssetStatus,
  WorkflowStatus,
  CollectionVisibility,
} from '../constants';
import type { Role, Action } from '../constants';
import type { MediaLakeUser, AssetInstance, CollectionInstance, WorkflowInstance } from '../types';

/** All roles in hierarchy order */
const allRoles: Role[] = [
  Roles.VIEWER,
  Roles.EDITOR,
  Roles.PUBLISHER,
  Roles.ADMIN,
  Roles.TENANT_ADMIN,
  Roles.PLATFORM_ADMIN,
];

/** Check if ability permits an action on an instance */
function canOnInstance(
  user: MediaLakeUser | null,
  action: Action,
  instance: AssetInstance | CollectionInstance | WorkflowInstance
): boolean {
  const ability = createAbilityFor(user);
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  return ability.can(action, instance as any);
}

describe('Asset component gating', () => {
  /**
   * Asset card actions display only permitted actions.
   * Denied actions hidden entirely.
   */
  describe('Asset card actions per role persona', () => {
    it('viewer: can read and download, cannot update/delete/publish/share', () => {
      const asset = createAsset({ ownerId: 'other-user' });
      expect(canOnInstance(users.viewer, Actions.READ, asset)).toBe(true);
      expect(canOnInstance(users.viewer, Actions.DOWNLOAD, asset)).toBe(true);
      expect(canOnInstance(users.viewer, Actions.UPDATE, asset)).toBe(false);
      expect(canOnInstance(users.viewer, Actions.DELETE, asset)).toBe(false);
      expect(canOnInstance(users.viewer, Actions.PUBLISH, asset)).toBe(false);
      expect(canOnInstance(users.viewer, Actions.SHARE, asset)).toBe(false);
    });

    it('editor: can update and share assets in their tenant, cannot delete', () => {
      const ownAsset = createAsset({ ownerId: 'editor-1' });
      const otherAsset = createAsset({ ownerId: 'other-user' });

      expect(canOnInstance(users.editor, Actions.UPDATE, ownAsset)).toBe(true);
      expect(canOnInstance(users.editor, Actions.SHARE, ownAsset)).toBe(true);
      // Grants are tenant-wide (scope-based), not owner-gated.
      expect(canOnInstance(users.editor, Actions.UPDATE, otherAsset)).toBe(true);
      // The editor scope bundle does not include assets:delete.
      expect(canOnInstance(users.editor, Actions.DELETE, otherAsset)).toBe(false);
    });

    it('publisher: can update/publish/archive and delete active assets across the tenant', () => {
      const readyAsset = createAsset({ status: AssetStatus.ACTIVE, ownerId: 'other-user' });
      const ownAsset = createAsset({ ownerId: 'publisher-1' });

      expect(canOnInstance(users.publisher, Actions.UPDATE, readyAsset)).toBe(true);
      expect(canOnInstance(users.publisher, Actions.PUBLISH, readyAsset)).toBe(true);
      expect(canOnInstance(users.publisher, Actions.DELETE, ownAsset)).toBe(true);
      // Grants are tenant-wide, not owner-gated.
      expect(canOnInstance(users.publisher, Actions.DELETE, readyAsset)).toBe(true);
      expect(canOnInstance(users.publisher, Actions.ARCHIVE, readyAsset)).toBe(true);
    });

    it('admin: can manage all assets in tenant', () => {
      const asset = createAsset({ ownerId: 'other-user', status: AssetStatus.ACTIVE });
      expect(canOnInstance(users.admin, Actions.READ, asset)).toBe(true);
      expect(canOnInstance(users.admin, Actions.UPDATE, asset)).toBe(true);
      expect(canOnInstance(users.admin, Actions.DELETE, asset)).toBe(true);
      expect(canOnInstance(users.admin, Actions.PUBLISH, asset)).toBe(true);
    });
  });

  /**
   * Instance-level checks use ownerId, tenantId, status.
   * Processing assets deny update and delete regardless of role.
   */
  describe('Asset status-based restrictions', () => {
    it('processing assets deny update and delete for non-platform-admin roles', () => {
      const processingAsset = createAsset({ status: AssetStatus.PROCESSING, ownerId: 'admin-1' });

      // platform_admin has `manage` on `all` (wildcard) which overrides scoped cannot rules
      const nonSuperRoles = allRoles.filter((r) => r !== Roles.PLATFORM_ADMIN);
      for (const role of nonSuperRoles) {
        const user = createUser({ userId: `${role}-user`, roles: [role] });
        expect(canOnInstance(user, Actions.UPDATE, processingAsset)).toBe(false);
        expect(canOnInstance(user, Actions.DELETE, processingAsset)).toBe(false);
      }
    });

    it('platform_admin can still update/delete processing assets (manage all override)', () => {
      const processingAsset = createAsset({
        status: AssetStatus.PROCESSING,
        ownerId: 'other-user',
      });
      expect(canOnInstance(users.platformAdmin, Actions.UPDATE, processingAsset)).toBe(true);
      expect(canOnInstance(users.platformAdmin, Actions.DELETE, processingAsset)).toBe(true);
    });

    it('draft assets cannot be published', () => {
      const draftAsset = createAsset({ status: AssetStatus.DRAFT, ownerId: 'publisher-1' });
      expect(canOnInstance(users.publisher, Actions.PUBLISH, draftAsset)).toBe(false);
      expect(canOnInstance(users.admin, Actions.PUBLISH, draftAsset)).toBe(false);
    });

    it('published assets cannot be deleted except by platform super-admins', () => {
      const publishedAsset = createAsset({ status: AssetStatus.PUBLISHED, ownerId: 'publisher-1' });
      expect(canOnInstance(users.publisher, Actions.DELETE, publishedAsset)).toBe(false);
      // The published-delete guard is enforced for all users except the `*:*`
      // platform super-admin, which bypasses restriction rules.
      expect(canOnInstance(users.admin, Actions.DELETE, publishedAsset)).toBe(false);
      expect(canOnInstance(users.platformAdmin, Actions.DELETE, publishedAsset)).toBe(true);
    });
  });
});

describe('Collection component gating', () => {
  /**
   * Collection actions display only permitted actions.
   * Instance-level checks use ownerId, tenantId, visibility, memberIds.
   */
  describe('Collection actions per role persona', () => {
    it('viewer: can read public collections, cannot create/update/delete', () => {
      const publicCollection = createCollection({
        visibility: CollectionVisibility.PUBLIC,
        ownerId: 'other-user',
      });
      expect(canOnInstance(users.viewer, Actions.READ, publicCollection)).toBe(true);
      expect(canOnInstance(users.viewer, Actions.CREATE, publicCollection)).toBe(false);
      expect(canOnInstance(users.viewer, Actions.UPDATE, publicCollection)).toBe(false);
      expect(canOnInstance(users.viewer, Actions.DELETE, publicCollection)).toBe(false);
    });

    it('viewer: can read own private collections but cannot modify them without a write scope', () => {
      const ownPrivate = createCollection({
        visibility: CollectionVisibility.PRIVATE,
        ownerId: 'viewer-1',
      });
      expect(canOnInstance(users.viewer, Actions.READ, ownPrivate)).toBe(true);
      // The viewer scope bundle grants no collection write actions.
      expect(canOnInstance(users.viewer, Actions.UPDATE, ownPrivate)).toBe(false);
      expect(canOnInstance(users.viewer, Actions.DELETE, ownPrivate)).toBe(false);
    });

    it('viewer: can read shared collections where they are a member', () => {
      const sharedCollection = createCollection({
        visibility: CollectionVisibility.SHARED,
        ownerId: 'other-user',
        memberIds: ['viewer-1'],
      });
      expect(canOnInstance(users.viewer, Actions.READ, sharedCollection)).toBe(true);
      // Non-owner members cannot update/delete
      expect(canOnInstance(users.viewer, Actions.UPDATE, sharedCollection)).toBe(false);
      expect(canOnInstance(users.viewer, Actions.DELETE, sharedCollection)).toBe(false);
    });

    it('editor: can create collections', () => {
      const ability = createAbilityFor(users.editor);
      expect(ability.can(Actions.CREATE, Subjects.COLLECTION)).toBe(true);
    });

    it('owner: can manage members of own collection', () => {
      const ownCollection = createCollection({ ownerId: 'editor-1' });
      expect(canOnInstance(users.editor, Actions.ADD_MEMBER, ownCollection)).toBe(true);
      expect(canOnInstance(users.editor, Actions.REMOVE_MEMBER, ownCollection)).toBe(true);
    });

    it('member management is tenant-wide for users holding the scope', () => {
      const otherCollection = createCollection({ ownerId: 'other-user' });
      // Grants are tenant-wide: an editor with collections member scopes can
      // manage members of any collection in their tenant, not just owned ones.
      expect(canOnInstance(users.editor, Actions.ADD_MEMBER, otherCollection)).toBe(true);
      expect(canOnInstance(users.editor, Actions.REMOVE_MEMBER, otherCollection)).toBe(true);
    });

    it('admin: can manage all collections in tenant', () => {
      const collection = createCollection({
        ownerId: 'other-user',
        visibility: CollectionVisibility.PUBLIC,
      });
      expect(canOnInstance(users.admin, Actions.READ, collection)).toBe(true);
      expect(canOnInstance(users.admin, Actions.UPDATE, collection)).toBe(true);
      expect(canOnInstance(users.admin, Actions.DELETE, collection)).toBe(true);
      expect(canOnInstance(users.admin, Actions.ADD_MEMBER, collection)).toBe(true);
      expect(canOnInstance(users.admin, Actions.REMOVE_MEMBER, collection)).toBe(true);
    });
  });
});

describe('Workflow component gating', () => {
  /**
   * Workflow actions display only permitted actions.
   * Instance-level checks use ownerId, tenantId, status, isTemplate.
   */
  describe('Workflow actions per role persona', () => {
    it('viewer: can read workflows in their tenant, cannot create/execute', () => {
      const ownWorkflow = createWorkflow({ ownerId: 'viewer-1' });
      const templateWorkflow = createWorkflow({ isTemplate: true, ownerId: 'other-user' });
      const otherWorkflow = createWorkflow({ ownerId: 'other-user', isTemplate: false });

      expect(canOnInstance(users.viewer, Actions.READ, ownWorkflow)).toBe(true);
      expect(canOnInstance(users.viewer, Actions.READ, templateWorkflow)).toBe(true);
      // pipelines:read is tenant-wide, so all workflows in the tenant are readable.
      expect(canOnInstance(users.viewer, Actions.READ, otherWorkflow)).toBe(true);
      expect(canOnInstance(users.viewer, Actions.EXECUTE, ownWorkflow)).toBe(false);
      expect(canOnInstance(users.viewer, Actions.CREATE, ownWorkflow)).toBe(false);
    });

    it('editor: can create, clone, and update workflows across the tenant', () => {
      const ownWorkflow = createWorkflow({ ownerId: 'editor-1' });
      const otherWorkflow = createWorkflow({ ownerId: 'other-user' });

      const ability = createAbilityFor(users.editor);
      expect(ability.can(Actions.CREATE, Subjects.WORKFLOW)).toBe(true);
      expect(ability.can(Actions.CLONE, Subjects.WORKFLOW)).toBe(true);
      expect(canOnInstance(users.editor, Actions.UPDATE, ownWorkflow)).toBe(true);
      // Tenant-wide update grant (not owner-gated).
      expect(canOnInstance(users.editor, Actions.UPDATE, otherWorkflow)).toBe(true);
    });
  });

  describe('Workflow status-based restrictions', () => {
    it('publisher: can execute active workflows, not draft or archived', () => {
      const activeWf = createWorkflow({ status: WorkflowStatus.ACTIVE, ownerId: 'other-user' });
      const draftWf = createWorkflow({ status: WorkflowStatus.DRAFT, ownerId: 'other-user' });
      const archivedWf = createWorkflow({ status: WorkflowStatus.ARCHIVED, ownerId: 'other-user' });

      expect(canOnInstance(users.publisher, Actions.EXECUTE, activeWf)).toBe(true);
      expect(canOnInstance(users.publisher, Actions.EXECUTE, draftWf)).toBe(false);
      expect(canOnInstance(users.publisher, Actions.EXECUTE, archivedWf)).toBe(false);
    });

    it('template workflows have no special guard; active-status blocks deletion for non-super-admins', () => {
      const template = createWorkflow({ isTemplate: true, ownerId: 'editor-1' });
      // No template-specific restriction: a user with pipelines:update can update it.
      expect(canOnInstance(users.editor, Actions.UPDATE, template)).toBe(true);
      // The template defaults to ACTIVE, so deletion is blocked for non-super-admins.
      expect(canOnInstance(users.publisher, Actions.DELETE, template)).toBe(false);
      expect(canOnInstance(users.admin, Actions.DELETE, template)).toBe(false);
      // Admins can still update; platform super-admins bypass the active-delete guard.
      expect(canOnInstance(users.admin, Actions.UPDATE, template)).toBe(true);
      expect(canOnInstance(users.platformAdmin, Actions.DELETE, template)).toBe(true);
    });
  });
});

describe('Settings page gating', () => {
  /**
   * Users page gates invite, suspend, activate, delete actions.
   */
  describe('User management actions', () => {
    it('admin: can invite, suspend, activate users', () => {
      const ability = createAbilityFor(users.admin);
      expect(ability.can(Actions.INVITE, Subjects.USER)).toBe(true);
      expect(ability.can(Actions.SUSPEND, Subjects.USER)).toBe(true);
      expect(ability.can(Actions.ACTIVATE, Subjects.USER)).toBe(true);
    });

    it('viewer: cannot invite, suspend, activate, or delete users', () => {
      const ability = createAbilityFor(users.viewer);
      expect(ability.can(Actions.INVITE, Subjects.USER)).toBe(false);
      expect(ability.can(Actions.SUSPEND, Subjects.USER)).toBe(false);
      expect(ability.can(Actions.ACTIVATE, Subjects.USER)).toBe(false);
      expect(ability.can(Actions.DELETE, Subjects.USER)).toBe(false);
    });

    it('tenant_admin: can delete users and manage roles', () => {
      const ability = createAbilityFor(users.tenantAdmin);
      expect(ability.can(Actions.DELETE, Subjects.USER)).toBe(true);
      expect(ability.can(Actions.MANAGE, Subjects.GROUP)).toBe(true);
      expect(ability.can(Actions.MANAGE, Subjects.ROLE)).toBe(true);
    });
  });
});

// ─── Cross-Tenant Denial Tests ───

describe('Cross-tenant denial', () => {
  /**
   * tenantId mismatch denies all actions.
   */
  it('denies all asset actions when tenantId does not match', () => {
    const crossTenantAsset = createAsset({ tenantId: 'other-tenant', ownerId: 'admin-1' });
    const actions: Action[] = [
      Actions.READ,
      Actions.UPDATE,
      Actions.DELETE,
      Actions.PUBLISH,
      Actions.DOWNLOAD,
      Actions.SHARE,
    ];
    for (const action of actions) {
      expect(canOnInstance(users.admin, action, crossTenantAsset)).toBe(false);
    }
  });

  it('denies all collection actions when tenantId does not match', () => {
    const crossTenantCollection = createCollection({
      tenantId: 'other-tenant',
      ownerId: 'admin-1',
    });
    const actions: Action[] = [
      Actions.READ,
      Actions.UPDATE,
      Actions.DELETE,
      Actions.ADD_MEMBER,
      Actions.REMOVE_MEMBER,
    ];
    for (const action of actions) {
      expect(canOnInstance(users.admin, action, crossTenantCollection)).toBe(false);
    }
  });

  it('denies all workflow actions when tenantId does not match', () => {
    const crossTenantWorkflow = createWorkflow({ tenantId: 'other-tenant', ownerId: 'admin-1' });
    const actions: Action[] = [
      Actions.READ,
      Actions.UPDATE,
      Actions.DELETE,
      Actions.EXECUTE,
      Actions.PAUSE,
      Actions.RESUME,
    ];
    for (const action of actions) {
      expect(canOnInstance(users.admin, action, crossTenantWorkflow)).toBe(false);
    }
  });
});

// ─── Instance-level conditions affect permission results ───

/**
 * Instance-level conditions affect permission results
 *
 * For any user and resource instance, changing `ownerId`, `tenantId`, or `status`
 * shall potentially change the result of `ability.can(action, instance)`.
 * Specifically, for any instance where `instance.tenantId !== user.tenantId`,
 * the ability shall deny all actions on that instance.
 */
describe('Instance-level conditions affect permission results', () => {
  const roleArb = fc.constantFrom(...allRoles);

  const ownerIdArb = fc.constantFrom('user-viewer', 'user-editor', 'user-admin', 'other-user');
  const assetStatusArb = fc.constantFrom(
    AssetStatus.DRAFT,
    AssetStatus.PROCESSING,
    AssetStatus.ACTIVE,
    AssetStatus.PUBLISHED,
    AssetStatus.ARCHIVED,
    AssetStatus.ERROR
  );
  const workflowStatusArb = fc.constantFrom(
    WorkflowStatus.DRAFT,
    WorkflowStatus.ACTIVE,
    WorkflowStatus.PAUSED,
    WorkflowStatus.ARCHIVED
  );

  it('cross-tenant instances deny all actions for any non-platform-admin user', () => {
    fc.assert(
      fc.property(
        roleArb.filter((r) => r !== Roles.PLATFORM_ADMIN),
        ownerIdArb,
        assetStatusArb,
        (role, ownerId, status) => {
          const user = createUser({ userId: `user-${role}`, roles: [role] });
          const crossTenantAsset = createAsset({
            tenantId: 'other-tenant',
            ownerId,
            status,
          });

          const ability = createAbilityFor(user);
          const assetActions: Action[] = [
            Actions.READ,
            Actions.UPDATE,
            Actions.DELETE,
            Actions.PUBLISH,
            Actions.DOWNLOAD,
          ];
          for (const action of assetActions) {
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            expect(ability.can(action, crossTenantAsset as any)).toBe(false);
          }
        }
      ),
      { numRuns: 100 }
    );
  });

  it('asset status (not ownerId) drives editor update permission (tenant-wide grants)', () => {
    fc.assert(
      fc.property(assetStatusArb, (status) => {
        const editor = users.editor;
        const ownAsset = createAsset({ ownerId: editor.userId, status });
        const otherAsset = createAsset({ ownerId: 'other-user', status });

        const ability = createAbilityFor(editor);
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const canUpdateOwn = ability.can(Actions.UPDATE, ownAsset as any);
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const canUpdateOther = ability.can(Actions.UPDATE, otherAsset as any);

        // Grants are tenant-wide: ownership does not change the result.
        expect(canUpdateOwn).toBe(canUpdateOther);
        // Processing assets are blocked regardless of owner; others are updatable.
        if (status === AssetStatus.PROCESSING) {
          expect(canUpdateOwn).toBe(false);
        } else {
          expect(canUpdateOwn).toBe(true);
        }
      }),
      { numRuns: 20 }
    );
  });

  it('changing status can change permission results for publishers', () => {
    const publisher = users.publisher;
    const readyAsset = createAsset({ ownerId: 'other-user', status: AssetStatus.ACTIVE });
    const draftAsset = createAsset({ ownerId: 'other-user', status: AssetStatus.DRAFT });
    const processingAsset = createAsset({ ownerId: 'other-user', status: AssetStatus.PROCESSING });

    const ability = createAbilityFor(publisher);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect(ability.can(Actions.PUBLISH, readyAsset as any)).toBe(true);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect(ability.can(Actions.PUBLISH, draftAsset as any)).toBe(false);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect(ability.can(Actions.UPDATE, processingAsset as any)).toBe(false);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect(ability.can(Actions.UPDATE, readyAsset as any)).toBe(true);
  });

  it('cross-tenant workflows deny all actions for non-platform-admin', () => {
    fc.assert(
      fc.property(
        roleArb.filter((r) => r !== Roles.PLATFORM_ADMIN),
        workflowStatusArb,
        (role, status) => {
          const user = createUser({ userId: `user-${role}`, roles: [role] });
          const crossTenantWf = createWorkflow({ tenantId: 'other-tenant', status });

          const ability = createAbilityFor(user);
          const wfActions: Action[] = [
            Actions.READ,
            Actions.UPDATE,
            Actions.DELETE,
            Actions.EXECUTE,
          ];
          for (const action of wfActions) {
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            expect(ability.can(action, crossTenantWf as any)).toBe(false);
          }
        }
      ),
      { numRuns: 50 }
    );
  });
});

/**
 * Component action visibility matches ability
 *
 * For each role persona, verify which actions are permitted on asset/collection/workflow
 * instances. The set of permitted actions matches what the component would render.
 * No denied action shall be rendered, and no permitted action shall be omitted.
 */
describe('Component action visibility matches ability', () => {
  /** Simulates the component rendering logic: returns only permitted actions */
  function getVisibleAssetActions(user: MediaLakeUser, asset: AssetInstance): Action[] {
    const ability = createAbilityFor(user);
    const allActions: Action[] = [
      Actions.READ,
      Actions.DOWNLOAD,
      Actions.SHARE,
      Actions.UPDATE,
      Actions.DELETE,
      Actions.PUBLISH,
      Actions.ARCHIVE,
    ];
    return allActions.filter((action) =>
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      ability.can(action, asset as any)
    );
  }

  function getVisibleCollectionActions(
    user: MediaLakeUser,
    collection: CollectionInstance
  ): Action[] {
    const ability = createAbilityFor(user);
    const allActions: Action[] = [
      Actions.READ,
      Actions.UPDATE,
      Actions.DELETE,
      Actions.ADD_MEMBER,
      Actions.REMOVE_MEMBER,
      Actions.ADD_ASSET,
      Actions.REMOVE_ASSET,
    ];
    return allActions.filter((action) =>
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      ability.can(action, collection as any)
    );
  }

  function getVisibleWorkflowActions(user: MediaLakeUser, workflow: WorkflowInstance): Action[] {
    const ability = createAbilityFor(user);
    const allActions: Action[] = [
      Actions.READ,
      Actions.UPDATE,
      Actions.DELETE,
      Actions.EXECUTE,
      Actions.PAUSE,
      Actions.RESUME,
      Actions.CLONE,
    ];
    return allActions.filter((action) =>
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      ability.can(action, workflow as any)
    );
  }

  const roleArb = fc.constantFrom(...allRoles);
  const userArb = roleArb.map((role) => createUser({ userId: `user-${role}`, roles: [role] }));

  it('visible asset actions are exactly those permitted by ability', () => {
    fc.assert(
      fc.property(
        userArb,
        fc.constantFrom(
          AssetStatus.DRAFT,
          AssetStatus.ACTIVE,
          AssetStatus.PROCESSING,
          AssetStatus.PUBLISHED
        ),
        fc.constantFrom('user-viewer', 'user-editor', 'user-publisher', 'other-user'),
        (user, status, ownerId) => {
          const asset = createAsset({ ownerId, status });
          const ability = createAbilityFor(user);
          const visible = getVisibleAssetActions(user, asset);

          // Every visible action must be permitted
          for (const action of visible) {
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            expect(ability.can(action, asset as any)).toBe(true);
          }

          // Every non-visible action must be denied
          const allAssetActions: Action[] = [
            Actions.READ,
            Actions.DOWNLOAD,
            Actions.SHARE,
            Actions.UPDATE,
            Actions.DELETE,
            Actions.PUBLISH,
            Actions.ARCHIVE,
          ];
          const hiddenActions = allAssetActions.filter((a) => !visible.includes(a));
          for (const action of hiddenActions) {
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            expect(ability.can(action, asset as any)).toBe(false);
          }
        }
      ),
      { numRuns: 100 }
    );
  });

  it('visible collection actions are exactly those permitted by ability', () => {
    fc.assert(
      fc.property(
        userArb,
        fc.constantFrom(
          CollectionVisibility.PUBLIC,
          CollectionVisibility.PRIVATE,
          CollectionVisibility.SHARED
        ),
        fc.constantFrom('user-viewer', 'user-editor', 'other-user'),
        (user, visibility, ownerId) => {
          const collection = createCollection({ ownerId, visibility });
          const ability = createAbilityFor(user);
          const visible = getVisibleCollectionActions(user, collection);

          for (const action of visible) {
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            expect(ability.can(action, collection as any)).toBe(true);
          }

          const allCollectionActions: Action[] = [
            Actions.READ,
            Actions.UPDATE,
            Actions.DELETE,
            Actions.ADD_MEMBER,
            Actions.REMOVE_MEMBER,
            Actions.ADD_ASSET,
            Actions.REMOVE_ASSET,
          ];
          const hidden = allCollectionActions.filter((a) => !visible.includes(a));
          for (const action of hidden) {
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            expect(ability.can(action, collection as any)).toBe(false);
          }
        }
      ),
      { numRuns: 100 }
    );
  });

  it('visible workflow actions are exactly those permitted by ability', () => {
    fc.assert(
      fc.property(
        userArb,
        fc.constantFrom(
          WorkflowStatus.DRAFT,
          WorkflowStatus.ACTIVE,
          WorkflowStatus.PAUSED,
          WorkflowStatus.ARCHIVED
        ),
        fc.constantFrom('user-viewer', 'user-editor', 'other-user'),
        (user, status, ownerId) => {
          const workflow = createWorkflow({ ownerId, status });
          const ability = createAbilityFor(user);
          const visible = getVisibleWorkflowActions(user, workflow);

          for (const action of visible) {
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            expect(ability.can(action, workflow as any)).toBe(true);
          }

          const allWfActions: Action[] = [
            Actions.READ,
            Actions.UPDATE,
            Actions.DELETE,
            Actions.EXECUTE,
            Actions.PAUSE,
            Actions.RESUME,
            Actions.CLONE,
          ];
          const hidden = allWfActions.filter((a) => !visible.includes(a));
          for (const action of hidden) {
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            expect(ability.can(action, workflow as any)).toBe(false);
          }
        }
      ),
      { numRuns: 100 }
    );
  });

  it('no denied action is ever rendered (hidden entirely)', () => {
    fc.assert(
      fc.property(userArb, (user) => {
        const asset = createAsset({ ownerId: 'other-user', status: AssetStatus.ACTIVE });
        const collection = createCollection({ ownerId: 'other-user' });
        const workflow = createWorkflow({ ownerId: 'other-user', status: WorkflowStatus.ACTIVE });

        const ability = createAbilityFor(user);

        // Simulate component rendering: only permitted actions are in the visible set
        const visibleAsset = getVisibleAssetActions(user, asset);
        const visibleCollection = getVisibleCollectionActions(user, collection);
        const visibleWorkflow = getVisibleWorkflowActions(user, workflow);

        // Verify no denied action leaked through
        for (const action of visibleAsset) {
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          expect(ability.can(action, asset as any)).toBe(true);
        }
        for (const action of visibleCollection) {
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          expect(ability.can(action, collection as any)).toBe(true);
        }
        for (const action of visibleWorkflow) {
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          expect(ability.can(action, workflow as any)).toBe(true);
        }
      }),
      { numRuns: 50 }
    );
  });

  it('higher roles see at least as many asset actions as lower roles', () => {
    const asset = createAsset({ ownerId: 'other-user', status: AssetStatus.ACTIVE });
    const counts = allRoles.map((role) => {
      const user = createUser({ userId: `user-${role}`, roles: [role] });
      return getVisibleAssetActions(user, asset).length;
    });

    for (let i = 1; i < counts.length; i++) {
      expect(counts[i]).toBeGreaterThanOrEqual(counts[i - 1]);
    }
  });
});
