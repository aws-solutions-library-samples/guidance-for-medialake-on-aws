/**
 * Permission Set Constants
 *
 * Action categories, resource groups, and applicability matrix
 * for the permission matrix UI.
 */

import type { ActionCategory, ResourceGroup } from './types';

// Action Categories

export const ACTION_CATEGORIES: ActionCategory[] = [
  {
    id: 'crud',
    labelKey: 'ACTION_CATEGORIES.CRUD',
    actions: [
      { action: 'create', labelKey: 'ACTIONS.CREATE' },
      { action: 'read', labelKey: 'ACTIONS.READ' },
      { action: 'list', labelKey: 'ACTIONS.LIST' },
      { action: 'update', labelKey: 'ACTIONS.UPDATE' },
      { action: 'delete', labelKey: 'ACTIONS.DELETE' },
      { action: 'manage', labelKey: 'ACTIONS.MANAGE' },
    ],
  },
  {
    id: 'lifecycle',
    labelKey: 'ACTION_CATEGORIES.LIFECYCLE',
    actions: [
      { action: 'publish', labelKey: 'ACTIONS.PUBLISH' },
      { action: 'archive', labelKey: 'ACTIONS.ARCHIVE' },
      { action: 'restore', labelKey: 'ACTIONS.RESTORE' },
    ],
  },
  {
    id: 'execution',
    labelKey: 'ACTION_CATEGORIES.EXECUTION',
    actions: [
      { action: 'execute', labelKey: 'ACTIONS.EXECUTE' },
      // Models: run a model, and turn its safety checker off.
      { action: 'invoke', labelKey: 'ACTIONS.INVOKE' },
      { action: 'disable_safety', labelKey: 'ACTIONS.DISABLE_SAFETY' },
      { action: 'pause', labelKey: 'ACTIONS.PAUSE' },
      { action: 'resume', labelKey: 'ACTIONS.RESUME' },
      { action: 'clone', labelKey: 'ACTIONS.CLONE' },
    ],
  },
  {
    id: 'membership',
    labelKey: 'ACTION_CATEGORIES.MEMBERSHIP',
    actions: [
      { action: 'add', labelKey: 'ACTIONS.ADD' },
      { action: 'remove', labelKey: 'ACTIONS.REMOVE' },
      { action: 'transfer', labelKey: 'ACTIONS.TRANSFER' },
    ],
  },
  {
    id: 'admin',
    labelKey: 'ACTION_CATEGORIES.ADMIN',
    actions: [
      { action: 'configure', labelKey: 'ACTIONS.CONFIGURE' },
      { action: 'invite', labelKey: 'ACTIONS.INVITE' },
      { action: 'suspend', labelKey: 'ACTIONS.SUSPEND' },
      { action: 'activate', labelKey: 'ACTIONS.ACTIVATE' },
    ],
  },
  {
    id: 'content',
    labelKey: 'ACTION_CATEGORIES.CONTENT',
    actions: [
      { action: 'download', labelKey: 'ACTIONS.DOWNLOAD' },
      { action: 'share', labelKey: 'ACTIONS.SHARE' },
      { action: 'transcode', labelKey: 'ACTIONS.TRANSCODE' },
      { action: 'analyze', labelKey: 'ACTIONS.ANALYZE' },
    ],
  },
  {
    id: 'connector',
    labelKey: 'ACTION_CATEGORIES.CONNECTOR',
    actions: [
      { action: 'sync', labelKey: 'ACTIONS.SYNC' },
      { action: 'upgrade', labelKey: 'ACTIONS.UPGRADE' },
      { action: 'replay', labelKey: 'ACTIONS.REPLAY' },
      { action: 'discard', labelKey: 'ACTIONS.DISCARD' },
    ],
  },
  {
    id: 'space',
    labelKey: 'ACTION_CATEGORIES.SPACE',
    actions: [{ action: 'open', labelKey: 'ACTIONS.OPEN' }],
  },
  {
    id: 'audit',
    labelKey: 'ACTION_CATEGORIES.AUDIT',
    actions: [{ action: 'export', labelKey: 'ACTIONS.EXPORT' }],
  },
];

// Resource Groups

export const RESOURCE_GROUPS: ResourceGroup[] = [
  {
    id: 'content_management',
    labelKey: 'RESOURCE_GROUPS.CONTENT_MANAGEMENT',
    resources: [
      {
        resource: 'assets',
        labelKey: 'RESOURCES.ASSETS',
        isSubResource: false,
        applicableActions: [
          'create',
          'read',
          'list',
          'update',
          'delete',
          'manage',
          'publish',
          'archive',
          'restore',
          'download',
          'share',
          'transcode',
          'analyze',
        ],
      },
      {
        resource: 'assets.versions',
        labelKey: 'RESOURCES.ASSET_VERSIONS',
        isSubResource: true,
        parentResource: 'assets',
        applicableActions: ['create', 'read', 'list', 'delete', 'restore'],
      },
      {
        resource: 'assets.metadata',
        labelKey: 'RESOURCES.ASSET_METADATA',
        isSubResource: true,
        parentResource: 'assets',
        applicableActions: ['read', 'update', 'manage'],
      },
      {
        resource: 'assets.comments',
        labelKey: 'RESOURCES.ASSET_COMMENTS',
        isSubResource: true,
        parentResource: 'assets',
        applicableActions: ['create', 'read', 'list', 'update', 'delete'],
      },
      {
        resource: 'schemas',
        labelKey: 'RESOURCES.SCHEMAS',
        isSubResource: false,
        applicableActions: ['create', 'read', 'list', 'update', 'delete', 'manage'],
      },
    ],
  },
  {
    id: 'collaboration',
    labelKey: 'RESOURCE_GROUPS.COLLABORATION',
    resources: [
      {
        resource: 'collections',
        labelKey: 'RESOURCES.COLLECTIONS',
        isSubResource: false,
        applicableActions: [
          'create',
          'read',
          'list',
          'update',
          'delete',
          'manage',
          'publish',
          'archive',
          'restore',
          'share',
          'admin',
        ],
      },
      {
        resource: 'collections.grants',
        labelKey: 'RESOURCES.COLLECTION_GRANTS',
        isSubResource: true,
        parentResource: 'collections',
        applicableActions: ['add', 'remove', 'list'],
      },
      {
        resource: 'collections.items',
        labelKey: 'RESOURCES.COLLECTION_ITEMS',
        isSubResource: true,
        parentResource: 'collections',
        applicableActions: ['add', 'remove', 'list'],
      },
      {
        resource: 'collections.rules',
        labelKey: 'RESOURCES.COLLECTION_RULES',
        isSubResource: true,
        parentResource: 'collections',
        applicableActions: ['list', 'write'],
      },
      {
        resource: 'collection-types',
        labelKey: 'RESOURCES.COLLECTION_TYPES',
        isSubResource: false,
        applicableActions: ['create', 'read', 'list', 'update', 'delete'],
      },
      {
        resource: 'entities',
        labelKey: 'RESOURCES.ENTITIES',
        isSubResource: false,
        applicableActions: ['create', 'read', 'list', 'update', 'delete', 'manage'],
      },
    ],
  },
  {
    id: 'workflow_processing',
    labelKey: 'RESOURCE_GROUPS.WORKFLOW_PROCESSING',
    resources: [
      {
        resource: 'pipelines',
        labelKey: 'RESOURCES.PIPELINES',
        isSubResource: false,
        applicableActions: [
          'create',
          'read',
          'list',
          'update',
          'delete',
          'manage',
          'publish',
          'archive',
          'restore',
          'execute',
          'pause',
          'resume',
          'clone',
        ],
      },
      {
        resource: 'pipelines.executions',
        labelKey: 'RESOURCES.PIPELINE_EXECUTIONS',
        isSubResource: true,
        parentResource: 'pipelines',
        applicableActions: ['read', 'list', 'delete'],
      },
      {
        resource: 'pipelines.circuits',
        labelKey: 'RESOURCES.PIPELINE_CIRCUITS',
        isSubResource: true,
        parentResource: 'pipelines',
        applicableActions: ['create', 'read', 'list', 'update', 'delete', 'execute'],
      },
      {
        resource: 'pipelines.dlq',
        labelKey: 'RESOURCES.PIPELINE_DLQ',
        isSubResource: true,
        parentResource: 'pipelines',
        applicableActions: ['read', 'list', 'replay', 'discard'],
      },
      {
        // The node catalog AND its preset library — one capability for both, so
        // there is deliberately no `nodes.presets` row here. Only three actions
        // are reachable: `read` for every GET, `update` for every catalog and
        // preset write (including preset delete/restore, which sit on the update
        // tier by design), and `delete` for catalog deletion alone.
        resource: 'nodes',
        labelKey: 'RESOURCES.NODES',
        isSubResource: false,
        applicableActions: ['read', 'update', 'delete'],
      },
    ],
  },
  {
    id: 'external_connectors',
    labelKey: 'RESOURCE_GROUPS.EXTERNAL_CONNECTORS',
    resources: [
      {
        resource: 'connectors',
        labelKey: 'RESOURCES.CONNECTORS',
        isSubResource: false,
        applicableActions: [
          'create',
          'read',
          'list',
          'update',
          'delete',
          'manage',
          'configure',
          'sync',
          'upgrade',
        ],
      },
      {
        resource: 'connectors.operations',
        labelKey: 'RESOURCES.CONNECTOR_OPERATIONS',
        isSubResource: true,
        parentResource: 'connectors',
        applicableActions: ['read', 'list'],
      },
    ],
  },
  {
    id: 'security_access',
    labelKey: 'RESOURCE_GROUPS.SECURITY_ACCESS',
    resources: [
      {
        resource: 'users',
        labelKey: 'RESOURCES.USERS',
        isSubResource: false,
        applicableActions: [
          'create',
          'read',
          'list',
          'update',
          'delete',
          'manage',
          'invite',
          'suspend',
          'activate',
        ],
      },
      {
        resource: 'teams',
        labelKey: 'RESOURCES.TEAMS',
        isSubResource: false,
        applicableActions: ['create', 'read', 'list', 'update', 'delete', 'manage'],
      },
      {
        resource: 'teams.members',
        labelKey: 'RESOURCES.TEAM_MEMBERS',
        isSubResource: true,
        parentResource: 'teams',
        applicableActions: ['add', 'remove', 'list', 'transfer'],
      },
      {
        resource: 'permissions',
        labelKey: 'RESOURCES.PERMISSIONS',
        isSubResource: false,
        applicableActions: ['create', 'read', 'list', 'update', 'delete', 'manage'],
      },
      {
        resource: 'auth',
        labelKey: 'RESOURCES.AUTH',
        isSubResource: false,
        applicableActions: ['read', 'configure', 'manage'],
      },
      {
        resource: 'auth.idps',
        labelKey: 'RESOURCES.AUTH_IDPS',
        isSubResource: true,
        parentResource: 'auth',
        applicableActions: ['create', 'read', 'list', 'update', 'delete', 'configure'],
      },
      {
        resource: 'auth.apikeys',
        labelKey: 'RESOURCES.AUTH_API_KEYS',
        isSubResource: true,
        parentResource: 'auth',
        applicableActions: ['create', 'read', 'list', 'delete'],
      },
    ],
  },
  {
    id: 'platform_configuration',
    labelKey: 'RESOURCE_GROUPS.PLATFORM_CONFIGURATION',
    resources: [
      {
        resource: 'settings',
        labelKey: 'RESOURCES.SETTINGS',
        isSubResource: false,
        applicableActions: ['read', 'update', 'manage', 'configure'],
      },
      {
        resource: 'dashboards',
        labelKey: 'RESOURCES.DASHBOARDS',
        isSubResource: false,
        applicableActions: ['create', 'read', 'list', 'update', 'delete', 'manage'],
      },
      {
        resource: 'notifications',
        labelKey: 'RESOURCES.NOTIFICATIONS',
        isSubResource: false,
        applicableActions: ['read', 'list', 'update', 'delete', 'configure'],
      },
      {
        // Entry permissions of Spaces (`spaces.<id>:open`). The editor offers the
        // catalogued resource; a per-Space entry is created by the Assign screen.
        resource: 'spaces',
        labelKey: 'RESOURCES.SPACES',
        isSubResource: false,
        applicableActions: ['open'],
      },
      {
        resource: 'activity',
        labelKey: 'RESOURCES.ACTIVITY',
        isSubResource: false,
        applicableActions: ['read', 'list', 'export'],
      },
    ],
  },
  {
    id: 'ai_intelligence',
    labelKey: 'RESOURCE_GROUPS.AI_INTELLIGENCE',
    resources: [
      {
        resource: 'chat',
        labelKey: 'RESOURCES.CHAT',
        isSubResource: false,
        applicableActions: ['create', 'read', 'list', 'delete'],
      },
      {
        resource: 'prompts',
        labelKey: 'RESOURCES.PROMPTS',
        isSubResource: false,
        // `publish` and `execute` are what the route table enforces.
        applicableActions: [
          'create',
          'read',
          'list',
          'update',
          'delete',
          'publish',
          'execute',
          'manage',
        ],
      },
      {
        resource: 'models',
        labelKey: 'RESOURCES.MODELS',
        isSubResource: false,
        applicableActions: [
          'read',
          'create',
          'update',
          'delete',
          'invoke',
          'disable_safety',
          'manage',
        ],
      },
      {
        resource: 'search',
        labelKey: 'RESOURCES.SEARCH',
        isSubResource: false,
        applicableActions: ['read', 'list', 'configure'],
      },
    ],
  },
];

// Derived: Action Applicability Matrix

export const ACTION_APPLICABILITY_MATRIX: Record<string, Set<string>> = (() => {
  const matrix: Record<string, Set<string>> = {};
  for (const group of RESOURCE_GROUPS) {
    for (const resource of group.resources) {
      matrix[resource.resource] = new Set(resource.applicableActions);
    }
  }
  return matrix;
})();

// System Permission Sets

export const SYSTEM_PERMISSION_SET_IDS = [
  'system-viewer',
  'system-editor',
  'tenant-administrators',
  'platform-operators',
] as const;
