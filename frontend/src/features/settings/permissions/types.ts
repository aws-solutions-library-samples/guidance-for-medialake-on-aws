/**
 * Permission Set Management Types
 *
 * Core type definitions for the permission set management feature.
 */

export interface PermissionSet {
  permissionSetId: string;
  tenantId: string;
  name: string;
  description: string;
  permissions: Record<string, boolean>;
  /**
   * Machine-readable flag: `true` for the well-known system/platform sets
   * (`system-viewer`, `system-editor`, `tenant-administrators`, and in the
   * default tenant `platform-operators`). Derived
   * server-side from the ID; consumers must not persist it.
   */
  isSystem?: boolean;
  status: 'active' | 'archived';
  version: number;
  createdBy: string;
  updatedBy: string;
  createdAt: string;
  updatedAt: string;
  archivedAt?: string | null;
  scheduledPurgeAt?: string | null;
}

export interface PermissionRegistry {
  actions: Record<string, string[]>;
  resources: Record<string, string[]>;
}

export interface PermissionChange {
  resource: string;
  action: string;
  previousValue: boolean;
  newValue: boolean;
}

export interface ResourceGroup {
  id: string;
  labelKey: string;
  resources: ResourceDef[];
}

export interface ResourceDef {
  resource: string;
  labelKey: string;
  isSubResource: boolean;
  parentResource?: string;
  applicableActions: string[];
}

export interface ActionCategory {
  id: string;
  labelKey: string;
  actions: ActionDef[];
}

export interface ActionDef {
  action: string;
  labelKey: string;
}

export interface TeamAssignment {
  teamName: string;
  assignedBy: string;
  assignedAt: string;
}

/**
 * A user assigned a permission set. The list endpoint returns bare user ids
 * (Cognito subs); the panel enriches them with display name/email client-side
 * via the users lookup.
 */
export interface UserAssignment {
  userId: string;
}

export interface CreatePermissionSetInput {
  name: string;
  description: string;
  permissions: Record<string, boolean>;
}

export interface UpdatePermissionSetInput {
  name?: string;
  description?: string;
  permissions?: Record<string, boolean>;
}

export interface PermissionSetFilters {
  includeArchived?: boolean;
  cursor?: string;
  pageSize?: number;
}
