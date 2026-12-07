/**
 * Permission Helpers
 *
 * Utility functions for checking user permissions on assets.
 */

import type { AssetPermissions } from '../types';

/**
 * Check if a specific field is editable based on permissions.
 *
 * @param fieldName - Name of the field to check
 * @param permissions - Asset permissions object
 * @returns Whether the field is editable
 */
export function isFieldEditable(fieldName: string, permissions: AssetPermissions): boolean {
  if (!permissions.canEdit) {
    return false;
  }
  return permissions.editableFields.includes(fieldName);
}

/**
 * Check if user can perform a specific action on the asset.
 *
 * @param action - Action to check ('edit' | 'delete' | 'share' | 'download')
 * @param permissions - Asset permissions object
 * @returns Whether the action is permitted
 */
export function canPerformAction(
  action: 'edit' | 'delete' | 'share' | 'download',
  permissions: AssetPermissions
): boolean {
  switch (action) {
    case 'edit':
      return permissions.canEdit;
    case 'delete':
      return permissions.canDelete;
    case 'share':
      return permissions.canShare;
    case 'download':
      return permissions.canDownload;
    default:
      return false;
  }
}

/**
 * JWT claims structure for permissions
 */
interface JWTClaims {
  sub?: string;
  permissions?: string[];
  roles?: string[];
  groups?: string[];
  [key: string]: unknown;
}

/**
 * Parse permissions from JWT claims.
 * This is a simplified implementation - actual implementation would
 * depend on your JWT structure and permission model.
 *
 * @param claims - JWT claims object
 * @param assetOwnerId - ID of the asset owner
 * @returns Parsed permissions object
 */
export function parsePermissions(claims: JWTClaims, assetOwnerId: string): AssetPermissions {
  const userId = claims.sub || '';
  const permissions = claims.permissions || [];
  const roles = claims.roles || [];

  // Check if user is the owner
  const isOwner = userId === assetOwnerId;

  // Check for admin role
  const isAdmin = roles.includes('admin') || roles.includes('administrator');

  // Check for editor role
  const isEditor = roles.includes('editor') || permissions.includes('asset:edit');

  // Determine permissions based on roles and ownership
  const canEdit = isOwner || isAdmin || isEditor;
  const canDelete = isOwner || isAdmin;
  const canShare = isOwner || isAdmin || isEditor || permissions.includes('asset:share');
  const canDownload = true; // Default to true, can be restricted based on claims

  // Determine editable fields
  const editableFields: string[] = [];
  if (canEdit) {
    editableFields.push('title', 'description', 'tags');

    // Admins and owners can edit custom fields
    if (isOwner || isAdmin) {
      editableFields.push('customFields');
    }
  }

  return {
    canEdit,
    canDelete,
    canShare,
    canDownload,
    editableFields,
  };
}

/**
 * Get a list of all editable fields for display purposes.
 *
 * @param permissions - Asset permissions object
 * @returns Array of editable field names
 */
export function getEditableFields(permissions: AssetPermissions): string[] {
  return permissions.editableFields;
}

/**
 * Check if user has any edit permissions.
 *
 * @param permissions - Asset permissions object
 * @returns Whether user can edit any fields
 */
export function hasAnyEditPermission(permissions: AssetPermissions): boolean {
  return permissions.canEdit && permissions.editableFields.length > 0;
}

/**
 * Create a default permissions object for read-only access.
 *
 * @returns Read-only permissions object
 */
export function createReadOnlyPermissions(): AssetPermissions {
  return {
    canEdit: false,
    canDelete: false,
    canShare: false,
    canDownload: true,
    editableFields: [],
  };
}

/**
 * Create a default permissions object for full access (owner/admin).
 *
 * @returns Full access permissions object
 */
export function createFullAccessPermissions(): AssetPermissions {
  return {
    canEdit: true,
    canDelete: true,
    canShare: true,
    canDownload: true,
    editableFields: ['title', 'description', 'tags', 'customFields'],
  };
}
