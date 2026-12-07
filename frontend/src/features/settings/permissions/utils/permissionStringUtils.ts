/**
 * Permission String Utilities
 *
 * Parse and format permission strings in the `resource:action` format.
 */

/**
 * Parse a permission string like "assets:read" into resource and action parts.
 */
export function parsePermissionString(key: string): { resource: string; action: string } | null {
  const colonIdx = key.indexOf(':');
  if (colonIdx === -1) return null;
  return {
    resource: key.substring(0, colonIdx),
    action: key.substring(colonIdx + 1),
  };
}

/**
 * Format resource and action into a permission string like "assets:read".
 */
export function formatPermissionString(resource: string, action: string): string {
  return `${resource}:${action}`;
}
