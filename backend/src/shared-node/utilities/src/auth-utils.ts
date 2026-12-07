/**
 * Authentication and authorization utilities for Media Lake Node.js Lambda functions.
 *
 * Mirrors the Python shared_utilities.auth_utils module — same tenant
 * isolation, RBAC checks, and self-access enforcement.
 *
 * Usage:
 *   import { requireTenantMatch, requireSelfAccess } from '@medialake/utilities';
 *
 *   requireTenantMatch(ctx.tenantId, resourceTenantId);
 *   requireSelfAccess(ctx.userId, targetUserId);
 */

import { ForbiddenError, TenantMismatchError } from './exceptions.js';

/**
 * Verify JWT tenant matches the resource tenant.
 *
 * @throws {TenantMismatchError} If tenants don't match.
 */
export function requireTenantMatch(
    jwtTenantId: string,
    resourceTenantId: string,
): void {
    if (jwtTenantId !== resourceTenantId) {
        throw new TenantMismatchError(
            `Access denied: tenant '${jwtTenantId}' cannot access ` +
            `resources belonging to tenant '${resourceTenantId}'`,
        );
    }
}

/**
 * Verify the caller can access the target user's resources.
 *
 * @throws {ForbiddenError} If access is denied.
 */
export function requireSelfAccess(
    jwtUserId: string,
    targetUserId: string,
    options?: {
        allowAdmin?: boolean;
        /** The caller's scopes. A tenant admin holds `*:*`. */
        userPermissions?: string[];
    },
): void {
    if (jwtUserId === targetUserId) return;

    const allowAdmin = options?.allowAdmin ?? true;
    // Tenant admin is the `*:*` scope; team or group names are not authority.
    if (allowAdmin && (options?.userPermissions ?? []).includes('*:*')) {
        return;
    }

    throw new ForbiddenError(
        "Access denied: cannot access another user's resources",
    );
}

/**
 * Check if JWT claims include a specific permission.
 */
export function hasPermission(
    claims: Record<string, unknown>,
    permission: string,
): boolean {
    const permissions = extractPermissions(claims);
    return permissions.has(permission);
}

/**
 * Check if JWT claims include any of the specified permissions.
 */
export function hasAnyPermission(
    claims: Record<string, unknown>,
    ...permissions: string[]
): boolean {
    const userPermissions = extractPermissions(claims);
    return permissions.some((p) => userPermissions.has(p));
}

/**
 * Check if JWT claims include all of the specified permissions.
 */
export function hasAllPermissions(
    claims: Record<string, unknown>,
    ...permissions: string[]
): boolean {
    const userPermissions = extractPermissions(claims);
    return permissions.every((p) => userPermissions.has(p));
}

/**
 * Extract Bearer token from Authorization header.
 */
export function getTokenFromHeader(
    headers: Record<string, string>,
): string | null {
    const auth = headers.Authorization ?? headers.authorization ?? '';
    if (auth.startsWith('Bearer ')) {
        return auth.slice(7);
    }
    return null;
}

function extractPermissions(claims: Record<string, unknown>): Set<string> {
    const raw = String(claims['custom:permissions'] ?? '');
    if (!raw) return new Set();
    return new Set(
        raw
            .split(',')
            .map((p) => p.trim())
            .filter(Boolean),
    );
}
