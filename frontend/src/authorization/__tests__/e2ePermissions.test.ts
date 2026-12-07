/**
 * E2E Permission Scenarios — Integration Tests
 *
 * Comprehensive scenario tests that tie together navigation filtering,
 * route protection, and component-level gating for each role persona.
 *
 * For each role (viewer, editor, admin, tenant_admin, platform_admin):
 *   - Creates the user and ability
 *   - Verifies which primary nav items are visible
 *   - Verifies which settings menu items are visible
 *   - Verifies which routes are accessible vs denied
 *   - Verifies which component actions are available on sample instances
 *
 */

import { describe, it, expect } from 'vitest';
import { createAbilityFor } from '../ability';
import { users, createAsset, createCollection, createWorkflow } from './fixtures';
import { Actions, Subjects, AssetStatus, WorkflowStatus, CollectionVisibility } from '../constants';
import type { Action, Subject } from '../constants';
import type { MediaLakeUser, AssetInstance, CollectionInstance, WorkflowInstance } from '../types';

interface NavItem {
  id: string;
  permission?: { action: Action; subject: Subject };
}

const primaryNavItems: NavItem[] = [
  { id: 'home' },
  { id: 'workflows', permission: { action: 'read', subject: 'Workflow' } },
  { id: 'assets', permission: { action: 'read', subject: 'Asset' } },
  { id: 'collections', permission: { action: 'read', subject: 'Collection' } },
  { id: 'metadata', permission: { action: 'read', subject: 'Setting' } },
  { id: 'review', permission: { action: 'read', subject: 'Asset' } },
  { id: 'settings', permission: { action: 'read', subject: 'Setting' } },
];

const settingsMenuItems: NavItem[] = [
  { id: 'activity', permission: { action: 'view_audit', subject: 'AuditLog' } },
  { id: 'ai-models', permission: { action: 'read', subject: 'Integration' } },
  { id: 'api', permission: { action: 'read', subject: 'ApiKey' } },
  { id: 'connectors', permission: { action: 'read', subject: 'Integration' } },
  { id: 'teams', permission: { action: 'read', subject: 'Team' } },
  { id: 'permissions', permission: { action: 'read', subject: 'Role' } },
  { id: 'search', permission: { action: 'configure', subject: 'Tenant' } },
  // The platform tenants console (/platform/tenants) gates on the platform
  // plane, NOT the tenant resource — a tenant admin's `tenants:*` must NOT
  // unlock it (the platform-plane carve-out).
  { id: 'tenants', permission: { action: 'manage', subject: 'Platform' } },
  { id: 'users', permission: { action: 'read', subject: 'User' } },
];

const routePermissions: Array<{ route: string; action: Action; subject: Subject }> = [
  { route: '/assets', action: 'read', subject: 'Asset' },
  { route: '/collections', action: 'read', subject: 'Collection' },
  { route: '/workflows', action: 'read', subject: 'Workflow' },
  { route: '/workflows/integrations', action: 'read', subject: 'Integration' },
  { route: '/workflows/canvas', action: 'update', subject: 'Workflow' },
  { route: '/metadata', action: 'read', subject: 'Setting' },
  { route: '/settings', action: 'read', subject: 'Setting' },
  { route: '/settings/users', action: 'read', subject: 'User' },
  { route: '/settings/teams', action: 'read', subject: 'Team' },
  { route: '/settings/permissions', action: 'read', subject: 'Role' },
  { route: '/settings/connectors', action: 'read', subject: 'Integration' },
  { route: '/settings/activity', action: 'view_audit', subject: 'AuditLog' },
  { route: '/workflows/ai-models', action: 'read', subject: 'Model' },
  { route: '/settings/api', action: 'read', subject: 'ApiKey' },
  { route: '/settings/search', action: 'configure', subject: 'Tenant' },
  { route: '/search', action: 'read', subject: 'Asset' },
  { route: '/review', action: 'read', subject: 'Asset' },
];

// Platform-plane routes — gated on the platform plane (carve-out).
// Only a real platform admin (holding `platform.*`) reaches these; a tenant
// admin / tenant super-admin (`tenants:*` / `*:*`) does NOT.
const platformRoutePermissions: Array<{ route: string; action: Action; subject: Subject }> = [
  { route: '/platform', action: 'manage', subject: 'Platform' },
  { route: '/platform/tenants', action: 'manage', subject: 'Platform' },
  { route: '/platform/console', action: 'manage', subject: 'Platform' },
  // NB: /platform/audit is intentionally NOT here — audit is dual-scoped
  // (view_audit/AuditLog), so a tenant admin reaching it sees only their own
  // tenant. It is not a platform-exclusive route.
  // The observability surface is its own subject, not `Platform`. That separation is
  // the point: a platform admin can hold the console scope without the observability
  // one, and vice versa, so an operator can be given a failed-message inbox without
  // a query shell for OpenSearch and Neptune.
  { route: '/platform/observability', action: 'read', subject: 'PlatformObservability' },
  // Face indexes are biometric partitioning for a TARGET tenant, managed from the
  // platform plane (`platform.faces:*`). A tenant `*:*` must never reach them: the
  // carve-out keys on the capability, not the `/entities/...` path they are served on.
  {
    route: '/platform/tenants/$tenantId/face-indexes',
    action: 'read',
    subject: 'PlatformFaceIndex',
  },
];

function getVisibleNavIds(items: NavItem[], user: MediaLakeUser | null): string[] {
  const ability = createAbilityFor(user);
  return items
    .filter(
      (item) => !item.permission || ability.can(item.permission.action, item.permission.subject)
    )
    .map((item) => item.id);
}

function canAccessRoute(user: MediaLakeUser | null, action: Action, subject: Subject): boolean {
  const ability = createAbilityFor(user);
  return ability.can(action, subject);
}

function canOnInstance(
  user: MediaLakeUser,
  action: Action,
  instance: AssetInstance | CollectionInstance | WorkflowInstance
): boolean {
  const ability = createAbilityFor(user);
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  return ability.can(action, instance as any);
}

function getAccessibleRoutes(user: MediaLakeUser | null): string[] {
  return routePermissions
    .filter((rp) => canAccessRoute(user, rp.action, rp.subject))
    .map((rp) => rp.route);
}

function getDeniedRoutes(user: MediaLakeUser | null): string[] {
  return routePermissions
    .filter((rp) => !canAccessRoute(user, rp.action, rp.subject))
    .map((rp) => rp.route);
}

describe('E2E: Viewer persona', () => {
  const viewer = users.viewer;

  describe('navigation visibility', () => {
    it('sees home, assets, collections, review in primary nav', () => {
      const visible = getVisibleNavIds(primaryNavItems, viewer);
      expect(visible).toContain('home');
      expect(visible).toContain('assets');
      expect(visible).toContain('collections');
      expect(visible).toContain('review');
    });

    it('does not see settings or metadata in primary nav', () => {
      const visible = getVisibleNavIds(primaryNavItems, viewer);
      expect(visible).not.toContain('settings');
      expect(visible).not.toContain('metadata');
    });

    it('sees only api and users in settings menu (own-resource rules)', () => {
      const visible = getVisibleNavIds(settingsMenuItems, viewer);
      expect(visible).toContain('api');
      expect(visible).toContain('users');
      expect(visible).not.toContain('activity');
      expect(visible).not.toContain('tenants');
      expect(visible).not.toContain('teams');
      expect(visible).not.toContain('permissions');
      expect(visible).not.toContain('search');
    });
  });

  describe('route access', () => {
    it('can access /assets, /collections, /search, /review', () => {
      const accessible = getAccessibleRoutes(viewer);
      expect(accessible).toContain('/assets');
      expect(accessible).toContain('/collections');
      expect(accessible).toContain('/search');
      expect(accessible).toContain('/review');
    });

    it('is denied /settings, /metadata, platform surfaces', () => {
      const denied = getDeniedRoutes(viewer);
      expect(denied).toContain('/settings');
      expect(denied).toContain('/metadata');
      expect(denied).toContain('/settings/teams');
      expect(denied).toContain('/settings/activity');
      // Platform plane denied.
      expect(canAccessRoute(viewer, 'manage', 'Platform')).toBe(false);
    });
  });

  describe('component actions', () => {
    it('can read and download assets but not create, update, delete, or publish', () => {
      const asset = createAsset({ ownerId: 'other-user' });
      expect(canOnInstance(viewer, Actions.READ, asset)).toBe(true);
      expect(canOnInstance(viewer, Actions.DOWNLOAD, asset)).toBe(true);
      expect(canOnInstance(viewer, Actions.CREATE, asset)).toBe(false);
      expect(canOnInstance(viewer, Actions.UPDATE, asset)).toBe(false);
      expect(canOnInstance(viewer, Actions.DELETE, asset)).toBe(false);
      expect(canOnInstance(viewer, Actions.PUBLISH, asset)).toBe(false);
    });

    it('can read public collections but not create or manage', () => {
      const publicCol = createCollection({
        visibility: CollectionVisibility.PUBLIC,
        ownerId: 'other-user',
      });
      expect(canOnInstance(viewer, Actions.READ, publicCol)).toBe(true);
      expect(canOnInstance(viewer, Actions.UPDATE, publicCol)).toBe(false);
      expect(canOnInstance(viewer, Actions.DELETE, publicCol)).toBe(false);
      expect(canOnInstance(viewer, Actions.ADD_MEMBER, publicCol)).toBe(false);
    });

    it('cannot create or execute workflows', () => {
      const ability = createAbilityFor(viewer);
      expect(ability.can(Actions.CREATE, Subjects.WORKFLOW)).toBe(false);
      expect(ability.can(Actions.EXECUTE, Subjects.WORKFLOW)).toBe(false);
    });
  });
});

describe('E2E: Editor persona', () => {
  const editor = users.editor;

  describe('navigation visibility', () => {
    it('sees home, assets, collections, review in primary nav', () => {
      const visible = getVisibleNavIds(primaryNavItems, editor);
      expect(visible).toContain('home');
      expect(visible).toContain('assets');
      expect(visible).toContain('collections');
      expect(visible).toContain('review');
    });

    it('does not see settings or metadata', () => {
      const visible = getVisibleNavIds(primaryNavItems, editor);
      expect(visible).not.toContain('settings');
      expect(visible).not.toContain('metadata');
    });
  });

  describe('route access', () => {
    it('can access /assets, /collections', () => {
      expect(canAccessRoute(editor, 'read', 'Asset')).toBe(true);
      expect(canAccessRoute(editor, 'read', 'Collection')).toBe(true);
    });

    it('is denied /settings, /platform/tenants', () => {
      expect(canAccessRoute(editor, 'read', 'Setting')).toBe(false);
      expect(canAccessRoute(editor, 'manage', 'Tenant')).toBe(false);
    });
  });

  describe('component actions', () => {
    it('can update and share assets across the tenant (grants are not owner-gated)', () => {
      const ownAsset = createAsset({ ownerId: 'editor-1' });
      const otherAsset = createAsset({ ownerId: 'other-user' });

      expect(canOnInstance(editor, Actions.UPDATE, ownAsset)).toBe(true);
      expect(canOnInstance(editor, Actions.SHARE, ownAsset)).toBe(true);
      expect(canOnInstance(editor, Actions.UPDATE, otherAsset)).toBe(true);
    });

    it('can create collections and workflows', () => {
      const ability = createAbilityFor(editor);
      expect(ability.can(Actions.CREATE, Subjects.COLLECTION)).toBe(true);
      expect(ability.can(Actions.CREATE, Subjects.WORKFLOW)).toBe(true);
    });

    it('cannot manage tenants', () => {
      const ability = createAbilityFor(editor);
      expect(ability.can(Actions.MANAGE, Subjects.TENANT)).toBe(false);
    });
  });
});

describe('E2E: Admin persona', () => {
  const admin = users.admin;

  describe('navigation visibility', () => {
    it('sees all primary nav items including settings and metadata', () => {
      const visible = getVisibleNavIds(primaryNavItems, admin);
      expect(visible).toContain('home');
      expect(visible).toContain('workflows');
      expect(visible).toContain('assets');
      expect(visible).toContain('collections');
      expect(visible).toContain('metadata');
      expect(visible).toContain('review');
      expect(visible).toContain('settings');
    });

    it('sees activity, ai-models, api, connectors, users in settings but not tenants or search', () => {
      const visible = getVisibleNavIds(settingsMenuItems, admin);
      expect(visible).toContain('activity');
      expect(visible).toContain('ai-models');
      expect(visible).toContain('api');
      expect(visible).toContain('connectors');
      expect(visible).toContain('users');
      expect(visible).not.toContain('tenants');
      expect(visible).not.toContain('search');
    });
  });

  describe('route access', () => {
    it('can access all standard routes', () => {
      expect(canAccessRoute(admin, 'read', 'Asset')).toBe(true);
      expect(canAccessRoute(admin, 'read', 'Collection')).toBe(true);
      expect(canAccessRoute(admin, 'read', 'Workflow')).toBe(true);
      expect(canAccessRoute(admin, 'read', 'Setting')).toBe(true);
      expect(canAccessRoute(admin, 'read', 'User')).toBe(true);
      expect(canAccessRoute(admin, 'read', 'Integration')).toBe(true);
      expect(canAccessRoute(admin, 'view_audit', 'AuditLog')).toBe(true);
    });

    it('is denied tenant management routes', () => {
      expect(canAccessRoute(admin, 'manage', 'Tenant')).toBe(false);
      expect(canAccessRoute(admin, 'configure', 'Tenant')).toBe(false);
    });
  });

  describe('component actions', () => {
    it('can manage all assets in tenant', () => {
      const asset = createAsset({ ownerId: 'other-user', status: AssetStatus.ACTIVE });
      expect(canOnInstance(admin, Actions.READ, asset)).toBe(true);
      expect(canOnInstance(admin, Actions.UPDATE, asset)).toBe(true);
      expect(canOnInstance(admin, Actions.DELETE, asset)).toBe(true);
      expect(canOnInstance(admin, Actions.PUBLISH, asset)).toBe(true);
    });

    it('can manage all collections in tenant', () => {
      const collection = createCollection({
        ownerId: 'other-user',
        visibility: CollectionVisibility.PUBLIC,
      });
      expect(canOnInstance(admin, Actions.READ, collection)).toBe(true);
      expect(canOnInstance(admin, Actions.UPDATE, collection)).toBe(true);
      expect(canOnInstance(admin, Actions.DELETE, collection)).toBe(true);
      expect(canOnInstance(admin, Actions.ADD_MEMBER, collection)).toBe(true);
    });

    it('can update templates; active workflows resist deletion except for super-admins', () => {
      const template = createWorkflow({ isTemplate: true, ownerId: 'other-user' });
      expect(canOnInstance(admin, Actions.UPDATE, template)).toBe(true);
      // Active workflows cannot be deleted by non-super-admins.
      expect(canOnInstance(admin, Actions.DELETE, template)).toBe(false);
      expect(canOnInstance(users.platformAdmin, Actions.DELETE, template)).toBe(true);
    });

    it('can invite, suspend, activate users', () => {
      const ability = createAbilityFor(admin);
      expect(ability.can(Actions.INVITE, Subjects.USER)).toBe(true);
      expect(ability.can(Actions.SUSPEND, Subjects.USER)).toBe(true);
      expect(ability.can(Actions.ACTIVATE, Subjects.USER)).toBe(true);
    });
  });
});

describe('E2E: Tenant Admin persona', () => {
  const tenantAdmin = users.tenantAdmin;

  describe('navigation visibility', () => {
    it('sees all primary nav items', () => {
      const visible = getVisibleNavIds(primaryNavItems, tenantAdmin);
      expect(visible).toEqual(primaryNavItems.map((i) => i.id));
    });

    it('sees all tenant-plane settings items including search, but NOT the platform tenants console', () => {
      const visible = getVisibleNavIds(settingsMenuItems, tenantAdmin);
      // Search (configure Tenant — tenant-scoped) is visible.
      expect(visible).toContain('search');
      // The `tenants` item is the PLATFORM tenants console (manage Platform) —
      // a tenant admin must NOT see it (platform-plane carve-out).
      expect(visible).not.toContain('tenants');
      // Every other tenant-plane item is visible.
      const tenantPlaneItems = settingsMenuItems.filter((i) => i.id !== 'tenants').map((i) => i.id);
      expect(visible).toEqual(tenantPlaneItems);
    });
  });

  describe('route access', () => {
    it('can access all tenant-plane routes', () => {
      for (const rp of routePermissions) {
        expect(canAccessRoute(tenantAdmin, rp.action, rp.subject)).toBe(true);
      }
    });

    it('is DENIED every platform-plane route (carve-out: `tenants:*` is not `platform.*`)', () => {
      for (const rp of platformRoutePermissions) {
        expect(canAccessRoute(tenantAdmin, rp.action, rp.subject)).toBe(false);
      }
    });
  });

  describe('component actions', () => {
    it('can manage all resources', () => {
      const asset = createAsset({ ownerId: 'other-user' });
      const collection = createCollection({ ownerId: 'other-user' });
      const workflow = createWorkflow({ ownerId: 'other-user', status: WorkflowStatus.DRAFT });

      expect(canOnInstance(tenantAdmin, Actions.UPDATE, asset)).toBe(true);
      expect(canOnInstance(tenantAdmin, Actions.DELETE, asset)).toBe(true);
      expect(canOnInstance(tenantAdmin, Actions.UPDATE, collection)).toBe(true);
      expect(canOnInstance(tenantAdmin, Actions.DELETE, collection)).toBe(true);
      expect(canOnInstance(tenantAdmin, Actions.UPDATE, workflow)).toBe(true);
      expect(canOnInstance(tenantAdmin, Actions.DELETE, workflow)).toBe(true);
    });

    it('can delete users and manage roles/teams', () => {
      const ability = createAbilityFor(tenantAdmin);
      expect(ability.can(Actions.DELETE, Subjects.USER)).toBe(true);
      expect(ability.can(Actions.MANAGE, Subjects.GROUP)).toBe(true);
      expect(ability.can(Actions.MANAGE, Subjects.ROLE)).toBe(true);
    });

    it('can manage tenants', () => {
      const ability = createAbilityFor(tenantAdmin);
      expect(ability.can(Actions.MANAGE, Subjects.TENANT)).toBe(true);
      expect(ability.can(Actions.CONFIGURE, Subjects.TENANT)).toBe(true);
    });
  });
});

describe('E2E: Platform Admin persona', () => {
  const platformAdmin = users.platformAdmin;

  describe('navigation visibility', () => {
    it('sees all primary nav items', () => {
      const visible = getVisibleNavIds(primaryNavItems, platformAdmin);
      expect(visible).toEqual(primaryNavItems.map((i) => i.id));
    });

    it('sees all settings menu items', () => {
      const visible = getVisibleNavIds(settingsMenuItems, platformAdmin);
      expect(visible).toEqual(settingsMenuItems.map((i) => i.id));
    });
  });

  describe('route access', () => {
    it('can access all tenant-plane routes', () => {
      for (const rp of routePermissions) {
        expect(canAccessRoute(platformAdmin, rp.action, rp.subject)).toBe(true);
      }
    });

    it('can access every platform-plane route (holds `platform.*`)', () => {
      for (const rp of platformRoutePermissions) {
        expect(canAccessRoute(platformAdmin, rp.action, rp.subject)).toBe(true);
      }
    });
  });

  describe('component actions', () => {
    it('can manage all resources including processing assets', () => {
      const processingAsset = createAsset({
        status: AssetStatus.PROCESSING,
        ownerId: 'other-user',
      });
      expect(canOnInstance(platformAdmin, Actions.UPDATE, processingAsset)).toBe(true);
      expect(canOnInstance(platformAdmin, Actions.DELETE, processingAsset)).toBe(true);
    });
  });
});

// ─── Persona: Tenant Super-Admin (`*:*` only — the carve-out proof) ───

describe('E2E: Tenant Super-Admin persona (platform-plane carve-out)', () => {
  const tenantSuperAdmin = users.tenantSuperAdmin;

  describe('navigation visibility', () => {
    it('sees all primary nav items (full tenant-plane wildcard)', () => {
      const visible = getVisibleNavIds(primaryNavItems, tenantSuperAdmin);
      expect(visible).toEqual(primaryNavItems.map((i) => i.id));
    });

    it('sees every tenant-plane settings item but NOT the platform tenants console', () => {
      const visible = getVisibleNavIds(settingsMenuItems, tenantSuperAdmin);
      expect(visible).not.toContain('tenants'); // platform plane
      expect(visible).toContain('search'); // tenant-scoped configure Tenant
      const tenantPlaneItems = settingsMenuItems.filter((i) => i.id !== 'tenants').map((i) => i.id);
      expect(visible).toEqual(tenantPlaneItems);
    });
  });

  describe('route access', () => {
    it('can access every tenant-plane route', () => {
      for (const rp of routePermissions) {
        expect(canAccessRoute(tenantSuperAdmin, rp.action, rp.subject)).toBe(true);
      }
    });

    it('is DENIED every platform-plane route — a tenant `*:*` never unlocks `platform.*`', () => {
      for (const rp of platformRoutePermissions) {
        expect(canAccessRoute(tenantSuperAdmin, rp.action, rp.subject)).toBe(false);
      }
    });
  });

  describe('component actions', () => {
    it('retains full tenant-plane management (manage all tenant resources)', () => {
      const ability = createAbilityFor(tenantSuperAdmin);
      expect(ability.can(Actions.MANAGE, Subjects.ASSET)).toBe(true);
      expect(ability.can(Actions.MANAGE, Subjects.TENANT)).toBe(true);
      expect(ability.can(Actions.CONFIGURE, Subjects.TENANT)).toBe(true);
      expect(ability.can(Actions.MANAGE, Subjects.USER)).toBe(true);
    });

    it('holds NO platform-plane capability', () => {
      const ability = createAbilityFor(tenantSuperAdmin);
      expect(ability.can(Actions.MANAGE, Subjects.PLATFORM)).toBe(false);
      expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_TENANT)).toBe(false);
      expect(ability.can(Actions.READ, Subjects.PLATFORM_TENANT)).toBe(false);
      expect(ability.can(Actions.MANAGE, Subjects.PLATFORM_MEMBER)).toBe(false);
    });
  });
});

// ─── Access-Denied Scenarios ───

describe('E2E: Access-denied scenarios', () => {
  it('viewer trying to access /settings → denied', () => {
    expect(canAccessRoute(users.viewer, 'read', 'Setting')).toBe(false);
  });

  it('viewer trying to access /metadata → denied', () => {
    expect(canAccessRoute(users.viewer, 'read', 'Setting')).toBe(false);
  });

  it('viewer trying to access /platform/tenants → denied', () => {
    expect(canAccessRoute(users.viewer, 'manage', 'Platform')).toBe(false);
  });

  it('editor trying to access /platform/tenants → denied', () => {
    expect(canAccessRoute(users.editor, 'manage', 'Platform')).toBe(false);
  });

  it('editor trying to access /settings → denied', () => {
    expect(canAccessRoute(users.editor, 'read', 'Setting')).toBe(false);
  });

  it('admin trying to manage tenants → denied', () => {
    expect(canAccessRoute(users.admin, 'manage', 'Tenant')).toBe(false);
  });

  it('admin trying to configure tenant search → denied', () => {
    expect(canAccessRoute(users.admin, 'configure', 'Tenant')).toBe(false);
  });

  it('unauthenticated user cannot access any protected route', () => {
    for (const rp of routePermissions) {
      expect(canAccessRoute(null, rp.action, rp.subject)).toBe(false);
    }
  });
});

// ─── Cross-Persona Comparison ───

describe('E2E: Cross-persona privilege escalation', () => {
  it('higher roles see at least as many primary nav items as lower roles', () => {
    const roleOrder = [
      users.viewer,
      users.editor,
      users.publisher,
      users.admin,
      users.tenantAdmin,
      users.platformAdmin,
    ];

    const counts = roleOrder.map((user) => getVisibleNavIds(primaryNavItems, user).length);

    for (let i = 1; i < counts.length; i++) {
      expect(counts[i]).toBeGreaterThanOrEqual(counts[i - 1]);
    }
  });

  it('higher roles see at least as many settings items as lower roles', () => {
    const roleOrder = [
      users.viewer,
      users.editor,
      users.publisher,
      users.admin,
      users.tenantAdmin,
      users.platformAdmin,
    ];

    const counts = roleOrder.map((user) => getVisibleNavIds(settingsMenuItems, user).length);

    for (let i = 1; i < counts.length; i++) {
      expect(counts[i]).toBeGreaterThanOrEqual(counts[i - 1]);
    }
  });

  it('higher roles can access at least as many routes as lower roles', () => {
    const roleOrder = [
      users.viewer,
      users.editor,
      users.publisher,
      users.admin,
      users.tenantAdmin,
      users.platformAdmin,
    ];

    const counts = roleOrder.map((user) => getAccessibleRoutes(user).length);

    for (let i = 1; i < counts.length; i++) {
      expect(counts[i]).toBeGreaterThanOrEqual(counts[i - 1]);
    }
  });
});

describe('E2E: Full flow scenarios', () => {
  it('as a viewer: can see Home/Assets/Collections/Review, cannot see Settings/Metadata, can read assets but not create them', () => {
    const viewer = users.viewer;
    const ability = createAbilityFor(viewer);

    // Nav
    const visibleNav = getVisibleNavIds(primaryNavItems, viewer);
    expect(visibleNav).toContain('home');
    expect(visibleNav).toContain('assets');
    expect(visibleNav).toContain('collections');
    expect(visibleNav).toContain('review');
    expect(visibleNav).not.toContain('settings');
    expect(visibleNav).not.toContain('metadata');

    // Routes
    expect(ability.can('read', 'Asset')).toBe(true);
    expect(ability.can('read', 'Collection')).toBe(true);
    expect(ability.can('read', 'Setting')).toBe(false);

    // Component actions
    expect(ability.can('create', 'Asset')).toBe(false);
    expect(ability.can('read', 'Asset')).toBe(true);
  });

  it('as an admin: can see all nav items, access all standard routes, manage assets/collections/workflows', () => {
    const admin = users.admin;
    const ability = createAbilityFor(admin);

    // Nav — all items visible
    const visibleNav = getVisibleNavIds(primaryNavItems, admin);
    expect(visibleNav).toContain('home');
    expect(visibleNav).toContain('workflows');
    expect(visibleNav).toContain('assets');
    expect(visibleNav).toContain('collections');
    expect(visibleNav).toContain('metadata');
    expect(visibleNav).toContain('review');
    expect(visibleNav).toContain('settings');

    // Routes — standard routes accessible
    expect(ability.can('read', 'Asset')).toBe(true);
    expect(ability.can('read', 'Setting')).toBe(true);
    expect(ability.can('read', 'User')).toBe(true);

    // But not tenant management
    expect(ability.can('manage', 'Tenant')).toBe(false);

    // Component actions — can manage resources
    const asset = createAsset({ ownerId: 'other-user', status: AssetStatus.ACTIVE });
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect(ability.can(Actions.UPDATE, asset as any)).toBe(true);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect(ability.can(Actions.DELETE, asset as any)).toBe(true);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect(ability.can(Actions.PUBLISH, asset as any)).toBe(true);
  });

  it('as a tenant_admin: can access tenant management routes and manage all resources', () => {
    const tenantAdmin = users.tenantAdmin;
    const ability = createAbilityFor(tenantAdmin);

    // All routes accessible
    for (const rp of routePermissions) {
      expect(ability.can(rp.action, rp.subject)).toBe(true);
    }

    // Tenant management
    expect(ability.can('manage', 'Tenant')).toBe(true);
    expect(ability.can('configure', 'Tenant')).toBe(true);

    // All resource management
    const asset = createAsset({ ownerId: 'other-user' });
    const collection = createCollection({ ownerId: 'other-user' });
    const workflow = createWorkflow({ ownerId: 'other-user', status: WorkflowStatus.ACTIVE });

    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect(ability.can(Actions.MANAGE, asset as any)).toBe(true);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect(ability.can(Actions.MANAGE, collection as any)).toBe(true);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect(ability.can(Actions.MANAGE, workflow as any)).toBe(true);
  });
});
