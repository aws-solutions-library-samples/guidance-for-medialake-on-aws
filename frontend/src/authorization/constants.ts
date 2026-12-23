/**
 * Authorization Constants
 *
 * Centralized constants for actions, subjects, and their hierarchies.
 * All permission checks should use these constants for type safety.
 *
 * Permission strings use the `resource:action` format with colon separation
 * and dotted sub-resource hierarchy (e.g., `teams.members:add`).
 */

/**
 * Actions that can be performed on resources.
 *
 * Organized by category matching the shared permission constants registry:
 * CRUD, lifecycle, execution, membership, admin, content, connector, audit, wildcard.
 */
export const Actions = {
  // CRUD operations
  CREATE: 'create',
  READ: 'read',
  LIST: 'list',
  UPDATE: 'update',
  DELETE: 'delete',
  MANAGE: 'manage',

  // Lifecycle actions
  PUBLISH: 'publish',
  ARCHIVE: 'archive',
  /** Withdraw a published schema major from new use (`schemas:deprecate`). */
  DEPRECATE: 'deprecate',
  RESTORE: 'restore',
  /** Permanently delete what Trash kept (`entities:purge`). */
  PURGE: 'purge',
  /**
   * Move an identity's kind / lifecycle / verification state (maps to
   * `entities:transition`). Distinct from `UPDATE` because
   * those fields are systemDefined: the Entity Service's promote / verify / merge
   * routes are their only writers, and `entities:update` deliberately does not
   * imply them — a user editing a name must not thereby be able to assert that a
   * person's identity was confirmed.
   */
  TRANSITION: 'transition',

  // Execution actions
  EXECUTE: 'execute',
  PAUSE: 'pause',
  RESUME: 'resume',
  CLONE: 'clone',

  // Model actions
  INVOKE: 'invoke',
  // Agent Fabric (FE "Screen inventory").
  EDIT: 'edit',
  DEPLOY: 'deploy',
  APPROVE: 'approve',

  // Membership actions
  ADD: 'add',
  REMOVE: 'remove',
  TRANSFER: 'transfer',

  // Admin actions
  CONFIGURE: 'configure',
  INVITE: 'invite',
  SUSPEND: 'suspend',
  ACTIVATE: 'activate',

  // Content actions
  DOWNLOAD: 'download',
  /** Move an asset's bytes to another storage tier or class (`assets:tier`). */
  TIER: 'tier',
  SHARE: 'share',
  TRANSCODE: 'transcode',
  ANALYZE: 'analyze',
  /** Create a typed relationship/link between entities (maps to `entities:link`). */
  LINK: 'link',

  // Registration actions
  /**
   * Register an asset without starting pipelines (maps to `assets:suppress_triggers`,
   * the `suppressTriggers` flag on POST /assets). Distinct from CREATE because a
   * tenant may rely on a pipeline running on every registration.
   */
  SUPPRESS_TRIGGERS: 'suppress_triggers',

  // Space entry action
  /**
   * Open a Space (`spaces.<id>:open`). The entry check names the Space (see
   * `utils/spaceAccess.ts`); there is deliberately no shared "Space" subject, because one
   * would let any Space's entry permission open every Space.
   */
  OPEN: 'open',

  // Connector actions
  SYNC: 'sync',
  UPGRADE: 'upgrade',
  REPLAY: 'replay',
  DISCARD: 'discard',

  // Audit actions
  EXPORT: 'export',
  /**
   * Read raw execution log CONTENT. Distinct from READ (status/timing
   * metadata): log lines can disclose payload detail, so log access is granted
   * separately and holding READ does not imply it.
   */
  READ_LOGS: 'read_logs',
  /** `agents:read_run_content`: another user's recorded run content. */
  READ_RUN_CONTENT: 'read_run_content',

  /** `collections.rules:write`: create, change and sync rules. */
  WRITE: 'write',
  /** `collections:admin`: the tenant admin views (orphaned collections). */
  ADMIN: 'admin',
  /**
   * @deprecated Use sub-resource subjects instead (e.g., `can('add', 'CollectionItem')`)
   */
  ADD_ASSET: 'add_asset',
  /**
   * @deprecated Use sub-resource subjects instead (e.g., `can('remove', 'CollectionItem')`)
   */
  REMOVE_ASSET: 'remove_asset',
} as const;

/**
 * Resource types (subjects) that actions can be performed on.
 *
 * Includes both top-level resources and sub-resource subjects that map
 * to the dotted resource hierarchy in permission strings.
 * E.g., `teams.members:add` maps to subject `TeamMember` with action `add`.
 */
export const Subjects = {
  // Core entities
  ASSET: 'Asset',
  COLLECTION: 'Collection',
  WORKFLOW: 'Workflow',
  PIPELINE: 'Pipeline',
  /**
   * `nodes` — the pipeline node catalog AND the node-preset library that hangs
   * off it (`/nodes/*`, `/nodes/{id}/presets/*`).
   *
   * A DISTINCT subject from `Pipeline`, mirroring the backend `nodes` resource.
   * Presets deliberately get no subject of their own: they are
   * not separately grantable from the catalog they belong to, so a preset read
   * is `Node:read` and every preset mutation is `Node:update`. Without this
   * entry the backend's `nodes:*` grants map to nothing and are SILENTLY
   * DROPPED by `mapBackendPermission` — the same failure `pipelines.costs`
   * documents in {@link RESOURCE_TO_SUBJECT}.
   */
  NODE: 'Node',
  CONNECTOR: 'Connector',

  // User management
  USER: 'User',
  /** @deprecated Use `Subjects.TEAM` instead. Kept for backward compatibility during groups→teams migration. */
  GROUP: 'Group',
  ROLE: 'Role',

  // Organization
  TENANT: 'Tenant',
  TEAM: 'Team',

  // System entities
  REPORT: 'Report',
  SETTING: 'Setting',
  INTEGRATION: 'Integration',
  API_KEY: 'ApiKey',
  WEBHOOK: 'Webhook',
  /** Tenant webhook policy (the ceiling endpoints are bounded by). Admin-only. */
  WEBHOOK_SETTINGS: 'WebhookSettings',
  JOB: 'Job',
  TASK: 'Task',

  // Sub-resource subjects (map to dotted resource hierarchy)
  TEAM_MEMBER: 'TeamMember',
  TEAM_INVITATION: 'TeamInvitation',
  TEAM_RESOURCE: 'TeamResource',
  TEAM_QUOTA: 'TeamQuota',
  COLLECTION_GRANT: 'CollectionGrant',
  COLLECTION_ITEM: 'CollectionItem',
  COLLECTION_RULE: 'CollectionRule',
  COLLECTION_TYPE: 'CollectionType',
  PIPELINE_EXECUTION: 'PipelineExecution',
  PIPELINE_DLQ: 'PipelineDlq',
  /** Cost attribution — grantable separately from run visibility. */
  PIPELINE_COST: 'PipelineCost',
  AUTH_IDP: 'AuthIdp',
  AUTH_API_KEY: 'AuthApiKey',
  CONNECTOR_OPERATION: 'ConnectorOperation',

  // Asset sub-resource subjects
  ASSET_VERSION: 'AssetVersion',
  ASSET_METADATA: 'AssetMetadata',
  ASSET_COMMENT: 'AssetComment',

  // Pipeline sub-resource subjects
  PIPELINE_CIRCUIT: 'PipelineCircuit',

  // Auth subject
  AUTH: 'Auth',

  // Content & feature subjects
  PROMPT: 'Prompt',
  REVIEW: 'Review',
  TEMPLATE: 'Template',
  CHAT: 'Chat',
  CONFIG: 'Config',
  SCHEMA: 'Schema',
  DASHBOARD: 'Dashboard',
  ENTITY: 'Entity',
  /**
   * `entities.activity` — an entity's change history. Its own subject so the
   * Activity tab follows `entities.activity:read` rather than `entities:read`.
   */
  ENTITY_ACTIVITY: 'EntityActivity',
  /**
   * `entities.faces` — an identity's stored face templates (biometric data). Its own
   * subject so "may this user read faces" follows `entities.faces:read`, which the
   * built-in Viewer does not hold, rather than `entities:read`, which it does.
   */
  ENTITY_FACE: 'EntityFace',
  // Entity View Definitions. A DISTINCT subject from `Entity`:
  // authoring the page composition for a type is a governance act, while
  // `Entity` is the record itself — a Viewer reads entities and must never
  // reach the view builder. Mirrors the backend `entity-views` resource.
  ENTITY_VIEW: 'EntityView',
  UPLOAD: 'Upload',
  // Upload targets' access settings (open / restricted / closed) and grants.
  // Distinct from `Upload` (sending files): managing who may upload is an
  // admin act. Mirrors the backend `uploads.aliases` resource.
  UPLOAD_TARGET: 'UploadTarget',
  SEARCH: 'Search',
  NOTIFICATION: 'Notification',
  ACTIVITY: 'Activity',
  PERMISSION: 'Permission',

  // AI model catalog (Models Service)
  MODEL: 'Model',
  MODEL_ALIAS: 'Alias',

  // Platform administration (service health & console)
  //
  // The platform plane is DISTINCT from tenant resources. A tenant admin
  // holding a tenant wildcard (`*:*` / `tenants:*`) must NOT gain any of these
  // — only an explicit `platform.*` scope may. This mirrors the backend
  // platform carve-out in `permission_granted` (see permissions.py). Each
  // platform sub-resource is its own subject so the mirror never over-grants
  // across the plane (e.g. `platform.console:read` must not satisfy
  // `platform.tenants:read`).
  /** `platform` / `platform.console` — the platform console/plane itself. */
  PLATFORM: 'Platform',
  /** `platform.tenants` — cross-tenant platform administration (NOT the tenant resource `Tenant`). */
  PLATFORM_TENANT: 'PlatformTenant',
  /** `platform.members` — platform-operator membership administration. */
  PLATFORM_MEMBER: 'PlatformMember',
  /**
   * `platform.observability` — the band timeline, queue inventory and the
   * failed-message inbox.
   *
   * Its own subject rather than folding into `Platform`, and that separation is the
   * point of the resource existing: the console runs arbitrary OpenSearch and
   * Neptune commands, so collapsing them would mean nobody could be given a DLQ
   * inbox without also being handed a query shell. `replay` and `discard` are
   * separately grantable on it, because re-injecting a customer payload onto a live
   * queue and destroying the last record of it are different privileges.
   */
  PLATFORM_OBSERVABILITY: 'PlatformObservability',
  /**
   * `platform.faces` — a tenant's face indexes (tenant-face-indexes): the default
   * Rekognition collection plus up to ten custom ones, their entity-type routing
   * and their erasure. Platform-namespaced because a tenant administrator may enroll
   * faces but may not decide how the tenant's biometric store is partitioned.
   */
  PLATFORM_FACE_INDEX: 'PlatformFaceIndex',
  /**
   * `platform.models` / `platform.locations` — self-hosted runtime models (install, upgrade,
   * uninstall) and the locations they run in. Deployment-wide, so platform-plane.
   */
  PLATFORM_MODEL: 'PlatformModel',
  /**
   * `platform.activity` — the cross-tenant lens on the activity stream
   * (/platform/activity, the platformScope toggle and the tenant facet). The
   * tenant-plane pair is `Activity` above: a tenant `*:*` lights that up and
   * never this one, mirroring the backend carve-out.
   */
  PLATFORM_ACTIVITY: 'PlatformActivity',

  // Agent Fabric (FE "Screen inventory"): `agents`, `skills`, `agents.servers`,
  // `agents.actions` and `platform.agents`. Without them these grants were
  // dropped in the browser and only a wildcard admin saw an agent screen.
  AGENT: 'Agent',
  SKILL: 'Skill',
  AGENT_SERVER: 'AgentServer',
  AGENT_ACTION: 'AgentAction',
  PLATFORM_AGENT: 'PlatformAgent',

  // Wildcard for platform admin
  ALL: 'all',
} as const;

/**
 * Platform-plane subjects — the affordances that ONLY a real `platform.*` scope
 * may unlock. A tenant wildcard (`*:*`) is subtracted from every subject in this
 * set by the scope→CASL translator, mirroring the backend carve-out. Keep this
 * in sync with the `platform*` entries in {@link RESOURCE_TO_SUBJECT}.
 */
export const PLATFORM_PLANE_SUBJECTS = [
  Subjects.PLATFORM,
  Subjects.PLATFORM_TENANT,
  Subjects.PLATFORM_MEMBER,
  Subjects.PLATFORM_OBSERVABILITY,
  Subjects.PLATFORM_FACE_INDEX,
  Subjects.PLATFORM_MODEL,
  Subjects.PLATFORM_ACTIVITY,
] as const;

/**
 * @deprecated Roles are replaced by permission-set-driven authorization.
 * All authorization now derives from `scopes` (permission strings) assigned via permission sets.
 * Kept for backward compatibility during migration.
 */
export const Roles = {
  VIEWER: 'viewer',
  EDITOR: 'editor',
  PUBLISHER: 'publisher',
  ADMIN: 'admin',
  TENANT_ADMIN: 'tenant_admin',
  PLATFORM_ADMIN: 'platform_admin',
} as const;

/**
 * @deprecated Role hierarchy is replaced by permission-set-driven authorization.
 * Kept for backward compatibility during migration.
 */
export const RoleHierarchy: Record<Role, number> = {
  [Roles.VIEWER]: 1,
  [Roles.EDITOR]: 2,
  [Roles.PUBLISHER]: 3,
  [Roles.ADMIN]: 4,
  [Roles.TENANT_ADMIN]: 5,
  [Roles.PLATFORM_ADMIN]: 6,
} as const;

/**
 * Asset status values that affect permissions.
 * Matches the canonical 11-value set from backend `shared/enums.py`.
 */
export const AssetStatus = {
  DRAFT: 'draft',
  UPLOADING: 'uploading',
  PROCESSING: 'processing',
  ACTIVE: 'active',
  PUBLISHED: 'published',
  IN_REVIEW: 'in_review',
  APPROVED: 'approved',
  QUARANTINED: 'quarantined',
  ARCHIVED: 'archived',
  DELETED: 'deleted',
  ERROR: 'error',
} as const;

/**
 * Workflow status values that affect permissions
 */
export const WorkflowStatus = {
  DRAFT: 'draft',
  ACTIVE: 'active',
  PAUSED: 'paused',
  ARCHIVED: 'archived',
} as const;

/**
 * The caller's effective level on one collection, as the API reports it in
 * `myPermission.level`. Ascending order; `owner` is held, never granted.
 */
export const CollectionAccessLevel = {
  VIEWER: 'viewer',
  CONTRIBUTOR: 'contributor',
  EDITOR: 'editor',
  ADMIN: 'admin',
  OWNER: 'owner',
} as const;

/**
 * Levels that may perform an action on a collection (mirrors `collection_access.py`).
 * Restriction rules refuse everything else, so an unknown level fails closed.
 */
export const COLLECTION_LEVELS_ALLOWED = {
  /** add or remove items */
  contribute: ['contributor', 'editor', 'admin', 'owner'],
  /** edit the collection and write rules */
  edit: ['editor', 'admin', 'owner'],
  /** manage grants */
  share: ['admin', 'owner'],
} as const;

// Type exports derived from constants
export type Action = (typeof Actions)[keyof typeof Actions];
export type Subject = (typeof Subjects)[keyof typeof Subjects];
/**
 * @deprecated Use permission-set-driven authorization instead of role checks.
 */
export type Role = (typeof Roles)[keyof typeof Roles];
export type AssetStatusType = (typeof AssetStatus)[keyof typeof AssetStatus];
export type WorkflowStatusType = (typeof WorkflowStatus)[keyof typeof WorkflowStatus];
export type CollectionAccessLevelType =
  (typeof CollectionAccessLevel)[keyof typeof CollectionAccessLevel];

/**
 * i18n translation key mappings
 */
export const PermissionErrorKeys = {
  NOT_AUTHENTICATED: 'ERRORS.NOT_AUTHENTICATED',
  NOT_AUTHORIZED: 'ERRORS.NOT_AUTHORIZED',
  TENANT_MISMATCH: 'ERRORS.TENANT_MISMATCH',
  PROCESSING_BLOCKED: 'ERRORS.PROCESSING_BLOCKED',
  DRAFT_PUBLISH_BLOCKED: 'ERRORS.DRAFT_PUBLISH_BLOCKED',
  OWNER_ONLY: 'ERRORS.OWNER_ONLY',
  ADMIN_ONLY: 'ERRORS.ADMIN_ONLY',
} as const;

export const ActionTranslationKeys: Record<Action, string> = {
  [Actions.CREATE]: 'ACTIONS.CREATE',
  [Actions.READ]: 'ACTIONS.READ',
  [Actions.LIST]: 'ACTIONS.LIST',
  [Actions.UPDATE]: 'ACTIONS.UPDATE',
  [Actions.DELETE]: 'ACTIONS.DELETE',
  [Actions.MANAGE]: 'ACTIONS.MANAGE',
  [Actions.PUBLISH]: 'ACTIONS.PUBLISH',
  [Actions.ARCHIVE]: 'ACTIONS.ARCHIVE',
  [Actions.DEPRECATE]: 'ACTIONS.DEPRECATE',
  [Actions.RESTORE]: 'ACTIONS.RESTORE',
  [Actions.PURGE]: 'ACTIONS.PURGE',
  [Actions.TRANSITION]: 'ACTIONS.TRANSITION',
  [Actions.DOWNLOAD]: 'ACTIONS.DOWNLOAD',
  [Actions.TIER]: 'ACTIONS.TIER',
  [Actions.SHARE]: 'ACTIONS.SHARE',
  [Actions.TRANSCODE]: 'ACTIONS.TRANSCODE',
  [Actions.ANALYZE]: 'ACTIONS.ANALYZE',
  [Actions.LINK]: 'ACTIONS.LINK',
  [Actions.SUPPRESS_TRIGGERS]: 'ACTIONS.SUPPRESS_TRIGGERS',
  [Actions.OPEN]: 'ACTIONS.OPEN',
  [Actions.EXECUTE]: 'ACTIONS.EXECUTE',
  [Actions.PAUSE]: 'ACTIONS.PAUSE',
  [Actions.RESUME]: 'ACTIONS.RESUME',
  [Actions.CLONE]: 'ACTIONS.CLONE',
  [Actions.INVOKE]: 'ACTIONS.INVOKE',
  [Actions.ADD]: 'ACTIONS.ADD',
  [Actions.REMOVE]: 'ACTIONS.REMOVE',
  [Actions.TRANSFER]: 'ACTIONS.TRANSFER',
  [Actions.SYNC]: 'ACTIONS.SYNC',
  [Actions.UPGRADE]: 'ACTIONS.UPGRADE',
  [Actions.REPLAY]: 'ACTIONS.REPLAY',
  [Actions.DISCARD]: 'ACTIONS.DISCARD',
  [Actions.CONFIGURE]: 'ACTIONS.CONFIGURE',
  [Actions.INVITE]: 'ACTIONS.INVITE',
  [Actions.SUSPEND]: 'ACTIONS.SUSPEND',
  [Actions.ACTIVATE]: 'ACTIONS.ACTIVATE',
  [Actions.EXPORT]: 'ACTIONS.EXPORT',
  [Actions.READ_LOGS]: 'ACTIONS.READ_LOGS',
  [Actions.READ_RUN_CONTENT]: 'ACTIONS.READ_RUN_CONTENT',
  [Actions.EDIT]: 'ACTIONS.EDIT',
  [Actions.DEPLOY]: 'ACTIONS.DEPLOY',
  [Actions.APPROVE]: 'ACTIONS.APPROVE',
  // Deprecated compound actions
  [Actions.WRITE]: 'ACTIONS.WRITE',
  [Actions.ADMIN]: 'ACTIONS.ADMIN',
  [Actions.ADD_ASSET]: 'ACTIONS.ADD_ASSET',
  [Actions.REMOVE_ASSET]: 'ACTIONS.REMOVE_ASSET',
};

export const SubjectTranslationKeys: Record<Subject, string> = {
  [Subjects.ASSET]: 'SUBJECTS.ASSET',
  [Subjects.COLLECTION]: 'SUBJECTS.COLLECTION',
  [Subjects.WORKFLOW]: 'SUBJECTS.WORKFLOW',
  [Subjects.PIPELINE]: 'SUBJECTS.PIPELINE',
  [Subjects.NODE]: 'SUBJECTS.NODE',
  [Subjects.CONNECTOR]: 'SUBJECTS.CONNECTOR',
  [Subjects.USER]: 'SUBJECTS.USER',
  [Subjects.GROUP]: 'SUBJECTS.GROUP',
  [Subjects.ROLE]: 'SUBJECTS.ROLE',
  [Subjects.TENANT]: 'SUBJECTS.TENANT',
  [Subjects.TEAM]: 'SUBJECTS.TEAM',
  [Subjects.REPORT]: 'SUBJECTS.REPORT',
  [Subjects.SETTING]: 'SUBJECTS.SETTING',
  [Subjects.INTEGRATION]: 'SUBJECTS.INTEGRATION',
  [Subjects.API_KEY]: 'SUBJECTS.API_KEY',
  [Subjects.WEBHOOK]: 'SUBJECTS.WEBHOOK',
  [Subjects.WEBHOOK_SETTINGS]: 'SUBJECTS.WEBHOOK_SETTINGS',
  [Subjects.JOB]: 'SUBJECTS.JOB',
  [Subjects.TASK]: 'SUBJECTS.TASK',
  [Subjects.TEAM_MEMBER]: 'SUBJECTS.TEAM_MEMBER',
  [Subjects.TEAM_INVITATION]: 'SUBJECTS.TEAM_INVITATION',
  [Subjects.TEAM_RESOURCE]: 'SUBJECTS.TEAM_RESOURCE',
  [Subjects.TEAM_QUOTA]: 'SUBJECTS.TEAM_QUOTA',
  [Subjects.COLLECTION_GRANT]: 'SUBJECTS.COLLECTION_GRANT',
  [Subjects.COLLECTION_ITEM]: 'SUBJECTS.COLLECTION_ITEM',
  [Subjects.COLLECTION_RULE]: 'SUBJECTS.COLLECTION_RULE',
  [Subjects.COLLECTION_TYPE]: 'SUBJECTS.COLLECTION_TYPE',
  [Subjects.PIPELINE_EXECUTION]: 'SUBJECTS.PIPELINE_EXECUTION',
  [Subjects.PIPELINE_DLQ]: 'SUBJECTS.PIPELINE_DLQ',
  [Subjects.PIPELINE_COST]: 'SUBJECTS.PIPELINE_COST',
  [Subjects.AUTH_IDP]: 'SUBJECTS.AUTH_IDP',
  [Subjects.AUTH_API_KEY]: 'SUBJECTS.AUTH_API_KEY',
  [Subjects.CONNECTOR_OPERATION]: 'SUBJECTS.CONNECTOR_OPERATION',
  [Subjects.ASSET_VERSION]: 'SUBJECTS.ASSET_VERSION',
  [Subjects.ASSET_METADATA]: 'SUBJECTS.ASSET_METADATA',
  [Subjects.ASSET_COMMENT]: 'SUBJECTS.ASSET_COMMENT',
  [Subjects.PIPELINE_CIRCUIT]: 'SUBJECTS.PIPELINE_CIRCUIT',
  [Subjects.AUTH]: 'SUBJECTS.AUTH',
  [Subjects.PROMPT]: 'SUBJECTS.PROMPT',
  [Subjects.REVIEW]: 'SUBJECTS.REVIEW',
  [Subjects.TEMPLATE]: 'SUBJECTS.TEMPLATE',
  [Subjects.CHAT]: 'SUBJECTS.CHAT',
  [Subjects.CONFIG]: 'SUBJECTS.CONFIG',
  [Subjects.SCHEMA]: 'SUBJECTS.SCHEMA',
  [Subjects.DASHBOARD]: 'SUBJECTS.DASHBOARD',
  [Subjects.ENTITY]: 'SUBJECTS.ENTITY',
  [Subjects.ENTITY_ACTIVITY]: 'SUBJECTS.ENTITY_ACTIVITY',
  [Subjects.ENTITY_FACE]: 'SUBJECTS.ENTITY_FACE',
  [Subjects.ENTITY_VIEW]: 'SUBJECTS.ENTITY_VIEW',
  [Subjects.UPLOAD]: 'SUBJECTS.UPLOAD',
  [Subjects.UPLOAD_TARGET]: 'SUBJECTS.UPLOAD_TARGET',
  [Subjects.SEARCH]: 'SUBJECTS.SEARCH',
  [Subjects.NOTIFICATION]: 'SUBJECTS.NOTIFICATION',
  [Subjects.ACTIVITY]: 'SUBJECTS.ACTIVITY',
  [Subjects.PERMISSION]: 'SUBJECTS.PERMISSION',
  [Subjects.MODEL]: 'SUBJECTS.MODEL',
  [Subjects.MODEL_ALIAS]: 'SUBJECTS.MODEL_ALIAS',
  [Subjects.PLATFORM]: 'SUBJECTS.PLATFORM',
  [Subjects.PLATFORM_TENANT]: 'SUBJECTS.PLATFORM_TENANT',
  [Subjects.PLATFORM_MEMBER]: 'SUBJECTS.PLATFORM_MEMBER',
  [Subjects.PLATFORM_OBSERVABILITY]: 'SUBJECTS.PLATFORM_OBSERVABILITY',
  [Subjects.PLATFORM_FACE_INDEX]: 'SUBJECTS.PLATFORM_FACE_INDEX',
  [Subjects.PLATFORM_MODEL]: 'SUBJECTS.PLATFORM_MODEL',
  [Subjects.PLATFORM_ACTIVITY]: 'SUBJECTS.PLATFORM_ACTIVITY',
  [Subjects.AGENT]: 'SUBJECTS.AGENT',
  [Subjects.SKILL]: 'SUBJECTS.SKILL',
  [Subjects.AGENT_SERVER]: 'SUBJECTS.AGENT_SERVER',
  [Subjects.AGENT_ACTION]: 'SUBJECTS.AGENT_ACTION',
  [Subjects.PLATFORM_AGENT]: 'SUBJECTS.PLATFORM_AGENT',
  [Subjects.ALL]: 'SUBJECTS.ALL',
};

/**
 * @deprecated Role translation keys are kept for backward compatibility during migration.
 */
export const RoleTranslationKeys: Record<Role, string> = {
  [Roles.VIEWER]: 'ROLES.VIEWER',
  [Roles.EDITOR]: 'ROLES.EDITOR',
  [Roles.PUBLISHER]: 'ROLES.PUBLISHER',
  [Roles.ADMIN]: 'ROLES.ADMIN',
  [Roles.TENANT_ADMIN]: 'ROLES.TENANT_ADMIN',
  [Roles.PLATFORM_ADMIN]: 'ROLES.PLATFORM_ADMIN',
};
