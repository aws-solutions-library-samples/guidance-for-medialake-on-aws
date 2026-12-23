/**
 * Maps backend permission strings (resource:action) to CASL subjects.
 */

export const RESOURCE_TO_SUBJECT: Record<string, string> = {
  agents: 'Agent',
  'agents.servers': 'AgentServer',
  'agents.actions': 'AgentAction',
  skills: 'Skill',
  'platform.agents': 'PlatformAgent',
  assets: 'Asset',
  collections: 'Collection',
  'collections.grants': 'CollectionGrant',
  'collections.items': 'CollectionItem',
  'collections.rules': 'CollectionRule',
  'collection-types': 'CollectionType',
  pipelines: 'Pipeline',
  'pipelines.executions': 'PipelineExecution',
  'pipelines.dlq': 'PipelineDlq',
  teams: 'Team',
  'teams.members': 'TeamMember',
  'teams.invitations': 'TeamInvitation',
  'teams.resources': 'TeamResource',
  'teams.quotas': 'TeamQuota',
  'auth.idps': 'AuthIdp',
  'auth.apikeys': 'AuthApiKey',
  apikeys: 'ApiKey',
  connectors: 'Connector',
  'connectors.operations': 'ConnectorOperation',
  integrations: 'Integration',
  // Inbound webhook endpoints, and separately the tenant's webhook policy so a
  // role that manages endpoints cannot loosen the ceiling (mirrors the backend).
  webhooks: 'Webhook',
  'webhooks.settings': 'WebhookSettings',
  'assets.versions': 'AssetVersion',
  'assets.metadata': 'AssetMetadata',
  'assets.comments': 'AssetComment',
  'pipelines.circuits': 'PipelineCircuit',
  // Cost attribution is its own subject because spend is commercially sensitive
  // in a way run status is not — a Viewer who can see that a run succeeded
  // should not automatically see what it cost. Without this entry the backend's
  // `pipelines.costs:read` grant maps to nothing and is silently dropped, which
  // would leave the cost UI permanently invisible even to an admin.
  'pipelines.costs': 'PipelineCost',
  // The node catalog + its preset library. Kept separate from `Pipeline` so a
  // Viewer's `pipelines:read` cannot light up preset authoring affordances, and
  // so the backend's `nodes:*` grants are not silently dropped here (the
  // `pipelines.costs` failure documented above). One subject for both halves:
  // presets are not separately grantable from the catalog they belong to.
  nodes: 'Node',
  auth: 'Auth',
  users: 'User',
  permissions: 'Permission',
  roles: 'Role',
  tenants: 'Tenant',
  groups: 'Group',
  settings: 'Setting',
  activity: 'Activity',
  notifications: 'Notification',
  uploads: 'Upload',
  'uploads.aliases': 'UploadTarget',
  search: 'Search',
  dashboards: 'Dashboard',
  entities: 'Entity',
  'entities.activity': 'EntityActivity',
  // Stored face templates. Without this entry `entities.faces:*` grants map to nothing
  // and are dropped, so the UI could not tell a reader who may list faces from one who
  // may not and would ask the server (a 403 in the console) for every person page.
  'entities.faces': 'EntityFace',
  // Entity view definitions. Without this entry the backend's
  // `entity-views:*` grants map to nothing and are SILENTLY DROPPED by
  // `mapBackendPermission`, which would leave the view builder invisible to
  // every non-wildcard role — the same failure `pipelines.costs` documents
  // above. Kept separate from `Entity` so a Viewer's `entities:read` can
  // never light up an authoring affordance.
  'entity-views': 'EntityView',
  schemas: 'Schema',
  prompts: 'Prompt',
  reviews: 'Review',
  templates: 'Template',
  chat: 'Chat',
  config: 'Config',
  models: 'Model',
  'models.aliases': 'Alias',
  // Platform plane — DISTINCT from the tenant resources above. `platform.tenants`
  // is cross-tenant platform administration and MUST NOT collapse into the
  // tenant-resource subject `Tenant` (a tenant admin holding `tenants:*` would
  // otherwise light up the platform console). Each platform sub-resource is its
  // own subject so the mirror never over-grants across the plane. Mirrors the
  // backend platform carve-out (permissions.py `permission_granted`).
  platform: 'Platform',
  'platform.console': 'Platform',
  'platform.tenants': 'PlatformTenant',
  'platform.members': 'PlatformMember',
  // This one entry is what makes a real platform admin's `platform.*:*` light up
  // the observability surface, via subjectsForResource's hierarchy expansion —
  // while a tenant `*:*` still gets nothing, because the bare wildcard is
  // deliberately not a platform resource.
  'platform.observability': 'PlatformObservability',
  // The cross-tenant lens on the activity stream. Its tenant-plane pair is the
  // `activity` entry above; same split as observability — `platform.*:*` lights
  // it up by hierarchy, a tenant `*:*` never does.
  'platform.activity': 'PlatformActivity',
  // A tenant's face indexes (tenant-face-indexes). Its own subject for the same
  // reason as observability: `platform.*:*` lights it up by hierarchy, a tenant
  // `*:*` never does, and `read` vs `manage` stay separately grantable.
  'platform.faces': 'PlatformFaceIndex',
  // Self-hosted runtime models and their locations (runtime-models-huggingface): the
  // `/models/runtime/*` routes need `platform.models` / `platform.locations`, so a tenant
  // admin's `models:*` must not light up the Self-hosted and Locations tabs.
  'platform.models': 'PlatformModel',
  'platform.locations': 'PlatformModel',
};

/**
 * Backend resources whose grants ALSO light up a second CASL subject.
 *
 * `Workflow` is this app's name for the backend `pipelines` resource: every
 * Workflows route, the left-menu section, `usePipelinePermissions` and the
 * pipeline list gate on `Workflow`, and the actions they ask for
 * (`read`, `update`, `execute`, `read_logs`, …) are `pipelines:*` actions. The
 * backend has no `workflows` resource, so a former `workflows: 'Workflow'`
 * entry here mapped a grant nothing ever issued; it only looked alive because
 * the persona fixtures granted `workflows:*`. Every non-wildcard role (Viewer,
 * Editor) was locked out of the whole Workflows area while the API served them
 * `pipelines:read`, `pipelines.executions:list` and the Playback reads. The
 * `Pipeline` subject the command palette and onboarding use is unchanged.
 */
export const RESOURCE_SUBJECT_ALIASES: Record<string, readonly string[]> = {
  pipelines: ['Workflow'],
};

export function mapBackendPermission(perm: string): { action: string; subject: string } | null {
  const colonIdx = perm.indexOf(':');
  if (colonIdx === -1) return null;
  const resource = perm.substring(0, colonIdx);
  const action = perm.substring(colonIdx + 1);
  const subject = RESOURCE_TO_SUBJECT[resource];
  if (!subject) return null;
  return { action, subject };
}

/**
 * True if a scope resource is in the platform namespace (`platform` or
 * `platform.<domain>`). Mirrors the backend `required_is_platform` check
 * (permissions.py). NOTE: the bare `*` wildcard is intentionally NOT platform —
 * a `*` resource never satisfies a platform requirement (the carve-out).
 */
export function isPlatformResource(resource: string): boolean {
  return resource === 'platform' || resource.startsWith('platform.');
}

/**
 * Resolves a scope's resource pattern to the CASL subject(s) it grants,
 * mirroring the backend `matches_resource` (permissions.py:154-191) in reverse:
 *
 * - **Exact resource** (`assets`) → its single mapped subject (`['Asset']`).
 * - **Hierarchy wildcard** (`platform.*`, `teams.*`) → every known resource
 *   equal to the prefix or starting with `prefix.`, mapped to subjects and
 *   de-duplicated (`platform.*` → `['Platform','PlatformTenant','PlatformMember']`).
 *   This is why a real platform admin holding `platform.*:*` sees the whole
 *   platform plane.
 *
 * The bare `*` resource wildcard is handled by the caller (it maps to CASL
 * `'all'`, not an enumerated subject list) and is not resolved here.
 *
 * @param resource - The resource part of a scope (no colon/action).
 * @returns The distinct subjects the pattern grants; empty if none are known.
 */
export function subjectsForResource(resource: string): string[] {
  // Hierarchy wildcard: `prefix.*` matches `prefix` and any `prefix.`-prefixed
  // resource (backend matches_resource rule 3).
  if (resource.endsWith('.*')) {
    const prefix = resource.slice(0, -2);
    const subjects = new Set<string>();
    for (const [knownResource, subject] of Object.entries(RESOURCE_TO_SUBJECT)) {
      if (knownResource === prefix || knownResource.startsWith(`${prefix}.`)) {
        subjects.add(subject);
        for (const alias of RESOURCE_SUBJECT_ALIASES[knownResource] ?? []) subjects.add(alias);
      }
    }
    return [...subjects];
  }

  // Exact resource.
  const subject = RESOURCE_TO_SUBJECT[resource];
  return subject ? [subject, ...(RESOURCE_SUBJECT_ALIASES[resource] ?? [])] : [];
}
