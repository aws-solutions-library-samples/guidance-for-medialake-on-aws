/**
 * Authorization Type Definitions
 *
 * Type-safe interfaces for the authorization system.
 */

import type { MongoAbility } from '@casl/ability';
import type {
  Action,
  Subject,
  Role,
  AssetStatusType,
  WorkflowStatusType,
  CollectionAccessLevelType,
} from './constants';

/**
 * Base conditions that can be used in CASL rules.
 * This union type represents all valid condition shapes.
 */
export interface BaseConditions {
  tenantId?: string;
  ownerId?: string;
  userId?: string;
  status?: AssetStatusType | WorkflowStatusType;
  /** The caller's level on a collection (`myPermission.level`); matched by restriction rules. */
  myLevel?: { $in?: string[]; $nin?: string[] };
  /** `myPermission.canDelete`: owner, owning-team admin or tenant admin. */
  canDelete?: { $ne: boolean };
  isTemplate?: boolean;
  isPublished?: boolean;
  roles?: { $elemMatch: { $eq: Role } };
  memberIds?: { $elemMatch: { $eq: string } };
}

/**
 * User object containing identity, scopes, teams, and tenant information.
 * This is the primary input for creating abilities.
 *
 * Authorization is now driven by `scopes` (permission strings from JWT)
 * and `teams` (team memberships). `roles` is kept but always empty.
 */
export interface MediaLakeUser {
  /** Unique user identifier */
  userId: string;
  /** Tenant identifier for multi-tenant isolation */
  tenantId: string;
  /** User email address */
  email: string;
  /**
   * @deprecated Use `scopes` for permission checks instead of role-based logic.
   * Kept for backward compatibility during migration.
   */
  roles?: Role[];
  /** OAuth scopes / permission strings (e.g., 'assets:read', 'teams.members:add') */
  scopes: string[];
  /** Team ids in the active tenant (from the custom:teams claim) */
  teams?: string[];
}

/**
 * Base interface for all subject instances with CASL type detection
 */
export interface SubjectInstance {
  /** CASL subject type identifier */
  __typename: Subject;
  /** Resource unique identifier */
  id: string;
  /** Tenant identifier for isolation */
  tenantId: string;
}

/**
 * Asset instance with permission-relevant fields
 */
export interface AssetInstance extends SubjectInstance {
  __typename: 'Asset';
  /** Owner user ID */
  ownerId: string;
  /** Current asset status */
  status: AssetStatusType;
  /** Whether asset is published */
  isPublished?: boolean;
}

/**
 * Collection instance with permission-relevant fields
 */
export interface CollectionInstance extends SubjectInstance {
  __typename: 'Collection';
  /** The caller's effective level, from the API's `myPermission.level`. */
  myLevel: CollectionAccessLevelType;
  /** From `myPermission.canDelete`: never derived from a grant. */
  canDelete: boolean;
}

/**
 * Workflow instance with permission-relevant fields
 */
export interface WorkflowInstance extends SubjectInstance {
  __typename: 'Workflow';
  /** Owner user ID */
  ownerId: string;
  /** Current workflow status */
  status: WorkflowStatusType;
  /** Whether this is a template workflow */
  isTemplate?: boolean;
}

/**
 * User instance for user management permissions
 */
export interface UserInstance extends SubjectInstance {
  __typename: 'User';
  /** The user's own ID (same as id) */
  userId: string;
  /** User's assigned roles */
  roles: Role[];
}

/**
 * Generic subject instance type union
 */
export type AnySubjectInstance =
  AssetInstance | CollectionInstance | WorkflowInstance | UserInstance | SubjectInstance;

/**
 * Abilities array type for CASL
 * Maps action-subject pairs to their allowed conditions
 *
 * Note: We use a permissive subject type to allow both string subjects
 * and typed instances (like AssetInstance, CollectionInstance, etc.)
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Abilities = [Action, any];

/**
 * CASL ability type for Media Lake
 * Supports both string subjects and typed instances
 *
 * Note: We use permissive types to allow CASL's MongoDB-style
 * conditions to work with our BaseConditions interface and to
 * support passing typed instances to ability.can().
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type AppAbility = MongoAbility<Abilities, any>;

/**
 * Permission check result with optional reason
 */
export interface PermissionCheckResult {
  /** Whether the action is allowed */
  allowed: boolean;
  /** Reason for denial (if not allowed) */
  reason?: string;
}

/**
 * Props for usePermission hook return value
 */
export interface UsePermissionReturn {
  /** Check if action is allowed on subject */
  can: (action: Action, subject: Subject, field?: string) => boolean;
  /** Check if action is denied on subject */
  cannot: (action: Action, subject: Subject, field?: string) => boolean;
  /** Check if action is allowed on specific instance */
  canOnInstance: <T extends AnySubjectInstance>(action: Action, instance: T) => boolean;
  /** Whether user is authenticated */
  isAuthenticated: boolean;
  /** Check if user has specific OAuth scope */
  hasScope: (scope: string) => boolean;
  /** Combined check: can perform action AND has scope */
  canWithScope: (action: Action, subject: Subject, scope: string) => boolean;
}

/**
 * Props for domain-specific permission hooks
 */
export interface UseDomainPermissionsReturn<T extends AnySubjectInstance> {
  /** Can read this resource type */
  canRead: boolean;
  /** Can create this resource type */
  canCreate: boolean;
  /** Can update this resource type */
  canUpdate: boolean;
  /** Can delete this resource type */
  canDelete: boolean;
  /** Check if can update specific instance */
  canUpdateThis: (instance: T) => boolean;
  /** Check if can delete specific instance */
  canDeleteThis: (instance: T) => boolean;
  /** Check if can update specific field */
  canUpdateField: (field: string) => boolean;
}

/**
 * Asset-specific permission return type
 */
export interface UseAssetPermissionsReturn extends UseDomainPermissionsReturn<AssetInstance> {
  /** Can publish assets */
  canPublish: boolean;
  /** Can download assets */
  canDownload: boolean;
  /** Can archive assets */
  canArchive: boolean;
  /** Can share assets */
  canShare: boolean;
  /** Check if can publish specific asset */
  canPublishThis: (asset: AssetInstance) => boolean;
}

/**
 * Collection-specific permission return type
 */
export interface UseCollectionPermissionsReturn extends UseDomainPermissionsReturn<CollectionInstance> {
  /** Can add grants (share) on collections, by permission set */
  canAddGrant: boolean;
  /** Can remove grants on collections, by permission set */
  canRemoveGrant: boolean;
  /** Can add items to collections, by permission set */
  canAddItem: boolean;
  /** Can write rules on collections, by permission set */
  canWriteRules: boolean;
  /** Can open the tenant admin views (orphaned collections) */
  canAdmin: boolean;
  /** Check if can manage grants on a specific collection (permission set AND level) */
  canManageGrantsOf: (collection: CollectionInstance) => boolean;
  /** Check if can add or remove items of a specific collection */
  canChangeItemsOf: (collection: CollectionInstance) => boolean;
  /** Check if can write rules of a specific collection */
  canWriteRulesOf: (collection: CollectionInstance) => boolean;
}

/**
 * Workflow-specific permission return type
 */
export interface UseWorkflowPermissionsReturn extends UseDomainPermissionsReturn<WorkflowInstance> {
  /** Can execute workflows */
  canExecute: boolean;
  /** Can pause workflows */
  canPause: boolean;
  /** Can resume workflows */
  canResume: boolean;
  /** Can clone workflows */
  canClone: boolean;
  /** Check if can execute specific workflow */
  canExecuteThis: (workflow: WorkflowInstance) => boolean;
}

/**
 * Props for PermissionProvider component
 */
export interface PermissionProviderProps {
  /** Current user (null if not authenticated) */
  user: MediaLakeUser | null;
  /** Whether user data is loading */
  loading?: boolean;
  /** Fallback to show while loading */
  loadingFallback?: React.ReactNode;
  /** Children to render */
  children: React.ReactNode;
}

/**
 * Props for PermissionGate component
 */
export interface PermissionGateProps {
  /** Action to check */
  action: Action;
  /** Subject to check against */
  subject: Subject;
  /** Optional instance for ABAC checks */
  instance?: AnySubjectInstance;
  /** Optional field for field-level checks */
  field?: string;
  /** Invert the check (show when cannot) */
  not?: boolean;
  /** Pass through mode - always render with allowed boolean */
  passThrough?: boolean;
  /** Fallback content when permission denied */
  fallback?: React.ReactNode;
  /** Whether to show fallback (default: false) */
  showFallback?: boolean;
  /** Children to render (or render function for passThrough) */
  children: React.ReactNode | ((allowed: boolean) => React.ReactNode);
}

/**
 * Props for RequirePermission component
 */
export interface RequirePermissionProps {
  /** Action to check */
  action: Action;
  /** Subject to check against */
  subject: Subject;
  /** Optional instance for ABAC checks */
  instance?: AnySubjectInstance;
  /** Redirect path when permission denied */
  redirectTo?: string;
  /** Custom access denied component */
  accessDenied?: React.ReactNode;
  /** Children to render when permitted */
  children: React.ReactNode;
}

/**
 * Props for MultiPermissionGate component
 */
export interface MultiPermissionGateProps {
  /** Array of permission checks */
  permissions: Array<{
    action: Action;
    subject: Subject;
    instance?: AnySubjectInstance;
  }>;
  /** Mode: 'all' requires all permissions, 'any' requires at least one */
  mode: 'all' | 'any';
  /** Fallback content when permission denied */
  fallback?: React.ReactNode;
  /** Children to render when permitted */
  children: React.ReactNode;
}

/**
 * Props for OwnerOnly component
 */
export interface OwnerOnlyProps {
  /** Resource with ownerId */
  resource: { ownerId: string };
  /** Current user ID */
  userId: string;
  /** Fallback content for non-owners */
  fallback?: React.ReactNode;
  /** Children to render for owner */
  children: React.ReactNode;
}
