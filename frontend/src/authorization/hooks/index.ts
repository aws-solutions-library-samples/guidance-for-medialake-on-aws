/**
 * Authorization Hooks
 *
 * Re-exports all authorization hooks for convenient importing.
 */

export { usePermission, UserContext } from './usePermission';
export { useAssetPermissions, useStorageTieringPermissions } from './useAssetPermissions';
export { useCollectionPermissions } from './useCollectionPermissions';
export { useWorkflowPermissions } from './useWorkflowPermissions';
export { useTeamPermissions } from './useTeamPermissions';
export { useEntityViewPermissions } from './useEntityViewPermissions';
export { useEntityFacePermissions } from './useEntityFacePermissions';
export { useSchemaPermissions } from './useSchemaPermissions';
export { useAuthorizationI18n } from './useAuthorizationI18n';

// Re-export types
export type { UseAuthorizationI18nReturn } from './useAuthorizationI18n';
export type { UseEntityFacePermissionsReturn } from './useEntityFacePermissions';
export type { UseEntityViewPermissionsReturn } from './useEntityViewPermissions';
export type { UseSchemaPermissionsReturn } from './useSchemaPermissions';
