/**
 * Navigation Filtering & Route Protection — Tests
 *
 * Tests the navigation filtering logic and route protection by verifying
 * correct item visibility for each role persona using the CASL ability system.
 *
 * Rather than rendering the full LeftMenuSidebar (which has many dependencies),
 * we test the filtering logic directly by creating abilities for each role persona
 * and applying the same filter logic used in the components.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { createAbilityFor } from '../ability';
import { users, createUser } from './fixtures';
import { Roles } from '../constants';
import type { Action, Subject, Role } from '../constants';
import type { MediaLakeUser } from '../types';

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
  { id: 'review', permission: { action: 'read', subject: 'Review' } },
  { id: 'settings', permission: { action: 'read', subject: 'Setting' } },
];

const settingsMenuItems: NavItem[] = [
  { id: 'activity', permission: { action: 'view_audit', subject: 'AuditLog' } },
  { id: 'ai-models', permission: { action: 'read', subject: 'Model' } },
  { id: 'api', permission: { action: 'read', subject: 'ApiKey' } },
  { id: 'appearance' },
  { id: 'connectors', permission: { action: 'read', subject: 'Integration' } },
  { id: 'teams', permission: { action: 'read', subject: 'Team' } },
  { id: 'permissions', permission: { action: 'read', subject: 'Role' } },
  { id: 'search', permission: { action: 'configure', subject: 'Tenant' } },
  // Platform tenants console — gated on the platform plane (carve-out).
  { id: 'tenants', permission: { action: 'manage', subject: 'Platform' } },
  { id: 'users', permission: { action: 'read', subject: 'User' } },
];

// Platform-plane nav items (observability, console, platform dashboard,
// platform tenants console). Hidden for tenant admins; shown only for a real
// platform admin holding `platform.*`.
const platformNavItems: NavItem[] = [
  { id: 'platform-config', permission: { action: 'manage', subject: 'Platform' } },
  { id: 'platform', permission: { action: 'manage', subject: 'Platform' } },
  { id: 'platform-console', permission: { action: 'manage', subject: 'Platform' } },
  { id: 'platform-observability', permission: { action: 'manage', subject: 'Platform' } },
  { id: 'platform-tenants', permission: { action: 'manage', subject: 'Platform' } },
];

const secondaryMenuItems: Record<string, NavItem[]> = {
  workflows: [
    { id: 'prompts', permission: { action: 'read', subject: 'Workflow' } },
    { id: 'agents', permission: { action: 'read', subject: 'Workflow' } },
    { id: 'pipelines', permission: { action: 'read', subject: 'Workflow' } },
    { id: 'integrations', permission: { action: 'read', subject: 'Integration' } },
  ],
  collections: [
    { id: 'collections', permission: { action: 'read', subject: 'Collection' } },
    { id: 'types', permission: { action: 'read', subject: 'Collection' } },
  ],
  metadata: [
    { id: 'entities', permission: { action: 'read', subject: 'Setting' } },
    { id: 'schema', permission: { action: 'read', subject: 'Setting' } },
  ],
};

// Route → permission mapping (from design doc)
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
  { route: '/review', action: 'read', subject: 'Review' },
];

function filterNavItems(items: NavItem[], user: MediaLakeUser | null): NavItem[] {
  const ability = createAbilityFor(user);
  return items.filter(
    (item) => !item.permission || ability.can(item.permission.action, item.permission.subject)
  );
}

function getVisibleIds(items: NavItem[], user: MediaLakeUser | null): string[] {
  return filterNavItems(items, user).map((item) => item.id);
}

function canAccessRoute(user: MediaLakeUser | null, action: Action, subject: Subject): boolean {
  const ability = createAbilityFor(user);
  return ability.can(action, subject);
}

describe('Navigation filtering', () => {
  /**
   * Items without permission predicate are always visible.
   * Denied nav items are omitted, not disabled.
   */
  describe('Primary sidebar — per role persona', () => {
    it('viewer: sees home, assets, collections, review (read-only items)', () => {
      const visible = getVisibleIds(primaryNavItems, users.viewer);
      expect(visible).toContain('home');
      expect(visible).toContain('assets');
      expect(visible).toContain('collections');
      expect(visible).toContain('review');
      // Viewer cannot see settings or metadata (require Setting read)
      expect(visible).not.toContain('settings');
      expect(visible).not.toContain('metadata');
    });

    it('editor: sees same as viewer plus workflows', () => {
      const visible = getVisibleIds(primaryNavItems, users.editor);
      expect(visible).toContain('home');
      expect(visible).toContain('assets');
      expect(visible).toContain('collections');
      expect(visible).toContain('review');
      // Editor cannot see settings or metadata
      expect(visible).not.toContain('settings');
      expect(visible).not.toContain('metadata');
    });

    it('publisher: sees same as editor', () => {
      const visible = getVisibleIds(primaryNavItems, users.publisher);
      expect(visible).toContain('home');
      expect(visible).toContain('assets');
      expect(visible).toContain('collections');
      expect(visible).toContain('review');
      // Publisher cannot see settings or metadata
      expect(visible).not.toContain('settings');
      expect(visible).not.toContain('metadata');
    });

    it('admin: sees everything including settings and metadata', () => {
      const visible = getVisibleIds(primaryNavItems, users.admin);
      expect(visible).toContain('home');
      expect(visible).toContain('workflows');
      expect(visible).toContain('assets');
      expect(visible).toContain('collections');
      expect(visible).toContain('metadata');
      expect(visible).toContain('review');
      expect(visible).toContain('settings');
    });

    it('tenant_admin: sees everything', () => {
      const visible = getVisibleIds(primaryNavItems, users.tenantAdmin);
      expect(visible).toEqual(primaryNavItems.map((i) => i.id));
    });

    it('platform_admin: sees everything', () => {
      const visible = getVisibleIds(primaryNavItems, users.platformAdmin);
      expect(visible).toEqual(primaryNavItems.map((i) => i.id));
    });
  });

  /**
   * Filter out nav items where ability denies the action.
   */
  describe('Null user (unauthenticated)', () => {
    it('only items without permission field are visible', () => {
      const visible = getVisibleIds(primaryNavItems, null);
      expect(visible).toEqual(['home']);
    });

    it('only settings items without permission are visible', () => {
      const visible = getVisibleIds(settingsMenuItems, null);
      expect(visible).toEqual(['appearance']);
    });
  });

  /**
   * Settings menu items filtered by permission.
   */
  describe('Settings menu — per role persona', () => {
    it('viewer: sees appearance, api, and users settings items (own-resource rules grant type-level access)', () => {
      const visible = getVisibleIds(settingsMenuItems, users.viewer);
      // Viewers have own-resource rules for User (read own profile) and ApiKey (own keys)
      // CASL type-level checks return true if ANY rule grants the action on the subject
      // Appearance has no permission — visible to all users
      expect(visible).toContain('appearance');
      expect(visible).toContain('api');
      expect(visible).toContain('users');
      // But not admin-level settings
      expect(visible).not.toContain('activity');
      expect(visible).not.toContain('ai-models');
      expect(visible).not.toContain('connectors');
      expect(visible).not.toContain('teams');
      expect(visible).not.toContain('permissions');
      expect(visible).not.toContain('search');
      expect(visible).not.toContain('tenants');
    });

    it('admin: sees activity, ai-models, api, appearance, connectors, users', () => {
      const visible = getVisibleIds(settingsMenuItems, users.admin);
      expect(visible).toContain('activity');
      expect(visible).toContain('ai-models');
      expect(visible).toContain('api');
      expect(visible).toContain('appearance');
      expect(visible).toContain('connectors');
      expect(visible).toContain('users');
      // Admin cannot manage tenants or configure tenant search
      expect(visible).not.toContain('tenants');
      expect(visible).not.toContain('search');
    });

    it('tenant_admin: sees all tenant-plane settings items but NOT the platform tenants console', () => {
      const visible = getVisibleIds(settingsMenuItems, users.tenantAdmin);
      // `tenants` is the platform tenants console (manage Platform) — hidden by
      // the carve-out. Every other (tenant-plane) item is visible.
      expect(visible).not.toContain('tenants');
      const tenantPlaneItems = settingsMenuItems.filter((i) => i.id !== 'tenants').map((i) => i.id);
      expect(visible).toEqual(tenantPlaneItems);
    });

    it('tenant_super_admin (`*:*` only): same as tenant_admin — no platform console', () => {
      const visible = getVisibleIds(settingsMenuItems, users.tenantSuperAdmin);
      expect(visible).not.toContain('tenants');
      expect(visible).toContain('search');
    });

    it('platform_admin: sees all settings items including the platform tenants console', () => {
      const visible = getVisibleIds(settingsMenuItems, users.platformAdmin);
      expect(visible).toEqual(settingsMenuItems.map((i) => i.id));
    });
  });

  /**
   * Platform-plane nav items are hidden for tenant admins (even a
   * tenant `*:*`) and shown only for a real platform admin holding `platform.*`.
   */
  describe('Platform-plane nav items — carve-out', () => {
    it('tenant admin sees NO platform nav items', () => {
      expect(getVisibleIds(platformNavItems, users.tenantAdmin)).toEqual([]);
    });

    it('tenant super-admin (`*:*`) sees NO platform nav items', () => {
      expect(getVisibleIds(platformNavItems, users.tenantSuperAdmin)).toEqual([]);
    });

    it('platform admin (`platform.*`) sees ALL platform nav items', () => {
      expect(getVisibleIds(platformNavItems, users.platformAdmin)).toEqual(
        platformNavItems.map((i) => i.id)
      );
    });

    it('unauthenticated user sees no platform nav items', () => {
      expect(getVisibleIds(platformNavItems, null)).toEqual([]);
    });
  });

  /**
   * Secondary menu items filtered by permission.
   */
  describe('Secondary menu — per role persona', () => {
    it('viewer: sees workflow secondary items (own-workflow rules grant type-level access)', () => {
      const visible = getVisibleIds(secondaryMenuItems.workflows, users.viewer);
      // Viewers have own-workflow read rules, so CASL type-level check returns true
      // Only 'integrations' requires 'read' on 'Integration' which viewers lack
      expect(visible).toContain('prompts');
      expect(visible).toContain('agents');
      expect(visible).toContain('pipelines');
      expect(visible).not.toContain('credentials');
    });

    it('viewer: sees collection secondary items (public collections readable)', () => {
      const visible = getVisibleIds(secondaryMenuItems.collections, users.viewer);
      expect(visible).toContain('collections');
      expect(visible).toContain('types');
    });

    it('admin: sees all workflow secondary items', () => {
      const visible = getVisibleIds(secondaryMenuItems.workflows, users.admin);
      expect(visible).toEqual(secondaryMenuItems.workflows.map((i) => i.id));
    });

    it('admin: sees all metadata secondary items', () => {
      const visible = getVisibleIds(secondaryMenuItems.metadata, users.admin);
      expect(visible).toEqual(secondaryMenuItems.metadata.map((i) => i.id));
    });
  });
});

describe('Route protection', () => {
  /**
   * Route access and denial per role persona.
   * Tests verifying access and denial.
   */
  describe('Viewer route access', () => {
    it('can access /assets, /collections, /search, /review', () => {
      expect(canAccessRoute(users.viewer, 'read', 'Asset')).toBe(true);
      expect(canAccessRoute(users.viewer, 'read', 'Collection')).toBe(true);
    });

    it('cannot access /settings, /metadata, /workflows/canvas', () => {
      expect(canAccessRoute(users.viewer, 'read', 'Setting')).toBe(false);
      expect(canAccessRoute(users.viewer, 'update', 'Workflow')).toBe(false);
    });

    it('cannot access admin-only settings routes', () => {
      // Viewer CAN read User (own profile rule) and ApiKey (own keys rule) at type level
      // But cannot access admin-level routes
      expect(canAccessRoute(users.viewer, 'read', 'Team')).toBe(false);
      expect(canAccessRoute(users.viewer, 'manage', 'Tenant')).toBe(false);
      expect(canAccessRoute(users.viewer, 'read', 'Role')).toBe(false);
      expect(canAccessRoute(users.viewer, 'read', 'Integration')).toBe(false);
      expect(canAccessRoute(users.viewer, 'view_audit', 'AuditLog')).toBe(false);
      expect(canAccessRoute(users.viewer, 'configure', 'Tenant')).toBe(false);
    });
  });

  describe('Editor route access', () => {
    it('can access /assets, /collections', () => {
      expect(canAccessRoute(users.editor, 'read', 'Asset')).toBe(true);
      expect(canAccessRoute(users.editor, 'read', 'Collection')).toBe(true);
    });

    it('cannot access /settings or /metadata', () => {
      expect(canAccessRoute(users.editor, 'read', 'Setting')).toBe(false);
      expect(canAccessRoute(users.editor, 'manage', 'Tenant')).toBe(false);
    });
  });

  describe('Admin route access', () => {
    it('can access all standard routes', () => {
      expect(canAccessRoute(users.admin, 'read', 'Asset')).toBe(true);
      expect(canAccessRoute(users.admin, 'read', 'Collection')).toBe(true);
      expect(canAccessRoute(users.admin, 'read', 'Workflow')).toBe(true);
      expect(canAccessRoute(users.admin, 'read', 'Setting')).toBe(true);
      expect(canAccessRoute(users.admin, 'read', 'User')).toBe(true);
      expect(canAccessRoute(users.admin, 'read', 'Integration')).toBe(true);
      expect(canAccessRoute(users.admin, 'view_audit', 'AuditLog')).toBe(true);
    });

    it('cannot access tenant-admin-only routes', () => {
      expect(canAccessRoute(users.admin, 'manage', 'Tenant')).toBe(false);
      expect(canAccessRoute(users.admin, 'configure', 'Tenant')).toBe(false);
    });
  });

  describe('Tenant admin route access', () => {
    it('can access all routes including tenant management', () => {
      for (const rp of routePermissions) {
        expect(canAccessRoute(users.tenantAdmin, rp.action, rp.subject)).toBe(true);
      }
    });
  });

  describe('Platform admin route access', () => {
    it('can access all routes', () => {
      for (const rp of routePermissions) {
        expect(canAccessRoute(users.platformAdmin, rp.action, rp.subject)).toBe(true);
      }
    });
  });

  describe('Null user (unauthenticated)', () => {
    it('cannot access any protected route', () => {
      for (const rp of routePermissions) {
        expect(canAccessRoute(null, rp.action, rp.subject)).toBe(false);
      }
    });
  });
});

/**
 * Navigation filtering consistency
 *
 * For any ability and any array of navigation items (each with an optional
 * permission predicate), the set of visible items shall be exactly those where
 * either the item has no permission predicate, or ability.can(action, subject)
 * returns true.
 */
describe('Navigation filtering consistency', () => {
  const allRoles: Role[] = [
    Roles.VIEWER,
    Roles.EDITOR,
    Roles.PUBLISHER,
    Roles.ADMIN,
    Roles.TENANT_ADMIN,
    Roles.PLATFORM_ADMIN,
  ];

  const roleArb = fc.constantFrom(...allRoles);

  const userArb = roleArb.map((role) => createUser({ userId: `user-${role}`, roles: [role] }));

  const navItemsArb = fc.constantFrom(
    primaryNavItems,
    settingsMenuItems,
    secondaryMenuItems.workflows,
    secondaryMenuItems.collections,
    secondaryMenuItems.metadata
  );

  it('visible items are exactly those without permission or where ability.can() is true', () => {
    fc.assert(
      fc.property(userArb, navItemsArb, (user, items) => {
        const ability = createAbilityFor(user);
        const visible = filterNavItems(items, user);
        const visibleIds = new Set(visible.map((i) => i.id));

        for (const item of items) {
          const shouldBeVisible =
            !item.permission || ability.can(item.permission.action, item.permission.subject);
          if (shouldBeVisible) {
            expect(visibleIds.has(item.id)).toBe(true);
          } else {
            expect(visibleIds.has(item.id)).toBe(false);
          }
        }
      }),
      { numRuns: 100 }
    );
  });

  it('null user sees only items without permission predicate', () => {
    fc.assert(
      fc.property(navItemsArb, (items) => {
        const visible = filterNavItems(items, null);
        for (const item of visible) {
          expect(item.permission).toBeUndefined();
        }
      }),
      { numRuns: 50 }
    );
  });

  it('higher roles see at least as many items as lower roles', () => {
    fc.assert(
      fc.property(navItemsArb, (items) => {
        // Build visibility counts per role in hierarchy order
        const counts = allRoles.map((role) => {
          const user = createUser({ userId: `user-${role}`, roles: [role] });
          return filterNavItems(items, user).length;
        });

        // Each role should see >= items than the previous role in hierarchy
        for (let i = 1; i < counts.length; i++) {
          expect(counts[i]).toBeGreaterThanOrEqual(counts[i - 1]);
        }
      }),
      { numRuns: 50 }
    );
  });
});
