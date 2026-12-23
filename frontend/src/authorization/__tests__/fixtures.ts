/**
 * Test Fixtures for Authorization
 *
 * Factory functions for creating test data with sensible defaults.
 */

import { Roles, AssetStatus, WorkflowStatus, CollectionAccessLevel } from '../constants';
import type { Role } from '../constants';
import type {
  MediaLakeUser,
  AssetInstance,
  CollectionInstance,
  WorkflowInstance,
  UserInstance,
} from '../types';

/**
 * Default tenant ID for tests.
 */
export const DEFAULT_TENANT_ID = 'tenant-123';

/**
 * Creates a user object with sensible defaults.
 *
 * @param overrides - Partial user properties to override defaults
 * @returns Complete MediaLakeUser object
 *
 * @example
 * const viewer = createUser({ roles: ['viewer'] });
 * const admin = createUser({ roles: ['admin'], userId: 'admin-1' });
 */
export function createUser(overrides: Partial<MediaLakeUser> = {}): MediaLakeUser {
  return {
    userId: 'user-1',
    tenantId: DEFAULT_TENANT_ID,
    email: 'user@example.com',
    roles: [Roles.VIEWER] as Role[],
    scopes: [],
    ...overrides,
  };
}

/**
 * Creates an asset instance with sensible defaults.
 *
 * @param overrides - Partial asset properties to override defaults
 * @returns Complete AssetInstance object
 *
 * @example
 * const asset = createAsset({ ownerId: 'user-1', status: 'ready' });
 */
export function createAsset(
  overrides: Partial<Omit<AssetInstance, '__typename'>> = {}
): AssetInstance {
  return {
    __typename: 'Asset',
    id: 'asset-1',
    tenantId: DEFAULT_TENANT_ID,
    ownerId: 'user-1',
    status: AssetStatus.ACTIVE,
    isPublished: false,
    ...overrides,
  };
}

/**
 * Creates a collection instance with sensible defaults.
 *
 * @param overrides - Partial collection properties to override defaults
 * @returns Complete CollectionInstance object
 *
 * @example
 * const collection = createCollection({ myLevel: 'viewer', canDelete: false });
 */
export function createCollection(
  overrides: Partial<Omit<CollectionInstance, '__typename'>> = {}
): CollectionInstance {
  return {
    __typename: 'Collection',
    id: 'collection-1',
    tenantId: DEFAULT_TENANT_ID,
    myLevel: CollectionAccessLevel.OWNER,
    canDelete: true,
    ...overrides,
  };
}

/**
 * Creates a workflow instance with sensible defaults.
 *
 * @param overrides - Partial workflow properties to override defaults
 * @returns Complete WorkflowInstance object
 *
 * @example
 * const workflow = createWorkflow({ status: 'active', isTemplate: false });
 */
export function createWorkflow(
  overrides: Partial<Omit<WorkflowInstance, '__typename'>> = {}
): WorkflowInstance {
  return {
    __typename: 'Workflow',
    id: 'workflow-1',
    tenantId: DEFAULT_TENANT_ID,
    ownerId: 'user-1',
    status: WorkflowStatus.ACTIVE,
    isTemplate: false,
    ...overrides,
  };
}

/**
 * Creates a user instance for user management tests.
 *
 * @param overrides - Partial user instance properties to override defaults
 * @returns Complete UserInstance object
 */
export function createUserInstance(
  overrides: Partial<Omit<UserInstance, '__typename'>> = {}
): UserInstance {
  return {
    __typename: 'User',
    id: 'user-2',
    tenantId: DEFAULT_TENANT_ID,
    userId: 'user-2',
    roles: [Roles.VIEWER] as Role[],
    ...overrides,
  };
}

/**
 * Canonical scope bundles per persona.
 *
 * Authorization is scope-driven (roles are deprecated and ignored by the
 * engine), so test personas are modelled as the permission scopes a user of
 * that role would carry in their JWT. Bundles are monotonic supersets:
 * viewer ⊂ editor ⊂ publisher, and admin ⊂ tenantAdmin. The platform admin
 * holds BOTH the tenant wildcard `*:*` (manage everything tenant-plane,
 * bypasses restrictions) AND the platform wildcard `platform.*:*` (the platform
 * plane — the console/tenants/members surfaces). The tenant super-admin holds
 * ONLY `*:*`: it manages the whole tenant plane but — per the platform
 * carve-out — is denied every `platform.*` affordance.
 *
 * Grants are tenant-wide (the scope model has no per-owner gating); instance
 * conditions like status and tenant isolation still come from restriction rules.
 */
const VIEWER_SCOPES = [
  'assets:read',
  'assets:download',
  'collections:read',
  // The backend's resource is `pipelines`; the UI subject is `Workflow`.
  'pipelines:read',
  'pipelines:list',
  'pipelines.executions:list',
  'users:read',
  'apikeys:read', // phantom, see ADMIN_SCOPES
  // Reviews: viewers may read/list reviews; object-level access is
  // enforced server-side. Mirrors the backend viewer permission set.
  'reviews:read',
  'reviews:list',
];

const EDITOR_SCOPES = [
  ...VIEWER_SCOPES,
  'assets:create',
  'assets:update',
  'assets:share',
  'collections:create',
  'collections:update',
  'collections:delete',
  'collections.grants:list',
  'collections.grants:add',
  'collections.grants:remove',
  'collections.items:add',
  'collections.items:remove',
  'collections.rules:write',
  'pipelines:create',
  'pipelines:update',
  'pipelines:clone',
];

const PUBLISHER_SCOPES = [
  ...EDITOR_SCOPES,
  'assets:publish',
  'assets:archive',
  'assets:delete',
  'pipelines:execute',
  'pipelines:delete',
];

const ADMIN_SCOPES = [
  'assets:*',
  'collections:*',
  'pipelines:*',
  'users:*',
  'teams:*',
  'integrations:*',
  // `apikeys:*` is a PHANTOM scope (the backend issues `auth.apikeys:*`);
  // kept until the ApiKey subject mapping is fixed — see
  // fixtureScopesParity.test.ts KNOWN_PHANTOM_MAPPINGS.
  'apikeys:*',
  // The activity stream (the backend's real `activity` resource → `Activity`).
  'activity:*',
  'settings:*',
  'reviews:*',
  // `groups:*` / `roles:*` are PHANTOM scopes too (no backend resource; the
  // permissions UI gates on `Role`). Same disposition as above.
  'groups:*',
  'roles:*',
  // Admins can read tenant settings, but not manage/configure the tenant
  // (those require tenants:* / configure, reserved for tenant admins).
  // `tenants:read` is a PHANTOM scope the backend never issues (it grants
  // `tenants.display:*`); kept until the `Tenant` subject mapping is fixed —
  // see fixtureScopesParity.test.ts KNOWN_PHANTOM_MAPPINGS.
  'tenants:read',
  // AI Models (`read Model`). A provisioned tenant's first admin holds `*:*`
  // (permissions/workers/provision_tenant), so the real role reaches the page;
  // the persona lacked the scope and only passed while the nav item gated on
  // the wrong subject (`Integration`).
  'models:*',
];

const TENANT_ADMIN_SCOPES = [
  ...ADMIN_SCOPES,
  'connectors:*',
  'tenants:*', // phantom, see above
  'permissions:*',
  'search:*',
];

/**
 * A pure tenant super-admin: the tenant wildcard only. Manages every
 * tenant-plane subject but — mirroring the backend carve-out
 * (`permissions.py` `permission_granted`) — must NOT unlock any `platform.*`
 * affordance. Used to prove the mirror's carve-out.
 */
export const TENANT_SUPER_ADMIN_SCOPES = ['*:*'];

/**
 * A real platform admin holds the tenant wildcard AND an explicit platform
 * wildcard, so it sees both the tenant plane and the platform console. The
 * `platform.*:*` grant is what a `*:*` alone (a tenant admin) never gets.
 */
const PLATFORM_ADMIN_SCOPES = ['*:*', 'platform.*:*'];

/**
 * Maps a (deprecated) role to its canonical permission-scope bundle.
 * Use with {@link createPersona} to build scope-driven test users.
 */
export const PERSONA_SCOPES: Record<Role, string[]> = {
  [Roles.VIEWER]: VIEWER_SCOPES,
  [Roles.EDITOR]: EDITOR_SCOPES,
  [Roles.PUBLISHER]: PUBLISHER_SCOPES,
  [Roles.ADMIN]: ADMIN_SCOPES,
  [Roles.TENANT_ADMIN]: TENANT_ADMIN_SCOPES,
  [Roles.PLATFORM_ADMIN]: PLATFORM_ADMIN_SCOPES,
};

/**
 * Creates a user carrying the canonical scope bundle for a persona role.
 *
 * @param role - The persona role whose scope bundle to apply
 * @param overrides - Partial user properties to override (e.g. userId, tenantId)
 * @returns A MediaLakeUser with scopes derived from the persona
 *
 * @example
 * const editor = createPersona(Roles.EDITOR, { userId: 'editor-1' });
 */
export function createPersona(role: Role, overrides: Partial<MediaLakeUser> = {}): MediaLakeUser {
  return createUser({ roles: [role] as Role[], scopes: PERSONA_SCOPES[role], ...overrides });
}

/**
 * Pre-built user fixtures for common test scenarios.
 */
export const users = {
  viewer: createPersona(Roles.VIEWER, { userId: 'viewer-1' }),
  editor: createPersona(Roles.EDITOR, { userId: 'editor-1' }),
  publisher: createPersona(Roles.PUBLISHER, { userId: 'publisher-1' }),
  admin: createPersona(Roles.ADMIN, { userId: 'admin-1' }),
  tenantAdmin: createPersona(Roles.TENANT_ADMIN, { userId: 'tenant-admin-1' }),
  platformAdmin: createPersona(Roles.PLATFORM_ADMIN, { userId: 'platform-admin-1' }),
  /**
   * Tenant super-admin: `*:*` ONLY (no platform grant). Manages the whole
   * tenant plane but is denied every platform-plane affordance by the
   * carve-out. Distinct from {@link users.platformAdmin}, which also holds
   * `platform.*:*`. Proves that a tenant wildcard never unlocks platform.
   */
  tenantSuperAdmin: createUser({
    userId: 'tenant-super-admin-1',
    roles: [Roles.TENANT_ADMIN],
    scopes: TENANT_SUPER_ADMIN_SCOPES,
  }),
  withWorkflowScope: createUser({
    userId: 'workflow-user-1',
    roles: [Roles.VIEWER],
    scopes: ['pipelines:read'],
  }),
  otherTenant: createPersona(Roles.ADMIN, {
    userId: 'other-user-1',
    tenantId: 'other-tenant',
  }),
  noTenant: createUser({
    userId: 'no-tenant-user',
    tenantId: '',
    roles: [Roles.ADMIN],
  }),
};

/**
 * Pre-built asset fixtures for common test scenarios.
 */
export const assets = {
  ready: createAsset({ id: 'ready-asset', status: AssetStatus.ACTIVE }),
  draft: createAsset({ id: 'draft-asset', status: AssetStatus.DRAFT }),
  processing: createAsset({ id: 'processing-asset', status: AssetStatus.PROCESSING }),
  published: createAsset({ id: 'published-asset', status: AssetStatus.PUBLISHED }),
  error: createAsset({ id: 'error-asset', status: AssetStatus.ERROR }),
  otherTenant: createAsset({ id: 'other-asset', tenantId: 'other-tenant' }),
  ownedByViewer: createAsset({ id: 'viewer-asset', ownerId: 'viewer-1' }),
  ownedByEditor: createAsset({ id: 'editor-asset', ownerId: 'editor-1' }),
};

/**
 * Pre-built collection fixtures for common test scenarios.
 */
export const collections = {
  /** Held at owner level: every level threshold is met and the caller may delete. */
  owned: createCollection({ id: 'owned-collection' }),
  asViewer: createCollection({
    id: 'viewer-collection',
    myLevel: CollectionAccessLevel.VIEWER,
    canDelete: false,
  }),
  asContributor: createCollection({
    id: 'contributor-collection',
    myLevel: CollectionAccessLevel.CONTRIBUTOR,
    canDelete: false,
  }),
  asEditor: createCollection({
    id: 'editor-collection',
    myLevel: CollectionAccessLevel.EDITOR,
    canDelete: false,
  }),
  asAdmin: createCollection({
    id: 'admin-collection',
    myLevel: CollectionAccessLevel.ADMIN,
    canDelete: false,
  }),
  otherTenant: createCollection({
    id: 'other-collection',
    tenantId: 'other-tenant',
  }),
};

/**
 * Pre-built workflow fixtures for common test scenarios.
 */
export const workflows = {
  active: createWorkflow({ id: 'active-workflow', status: WorkflowStatus.ACTIVE }),
  draft: createWorkflow({ id: 'draft-workflow', status: WorkflowStatus.DRAFT }),
  paused: createWorkflow({ id: 'paused-workflow', status: WorkflowStatus.PAUSED }),
  archived: createWorkflow({ id: 'archived-workflow', status: WorkflowStatus.ARCHIVED }),
  template: createWorkflow({ id: 'template-workflow', isTemplate: true }),
  otherTenant: createWorkflow({ id: 'other-workflow', tenantId: 'other-tenant' }),
};
