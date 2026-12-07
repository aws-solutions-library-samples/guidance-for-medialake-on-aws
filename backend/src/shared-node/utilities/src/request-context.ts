/**
 * Request-scoped context for Media Lake Node.js Lambda functions.
 *
 * Mirrors the Python shared_utilities.request_context module — same
 * RequestContext structure, same get/set/clear pattern.
 *
 * Node.js uses AsyncLocalStorage instead of Python's contextvars.
 *
 * Usage:
 *   import { getCurrentContext } from '@medialake/utilities';
 *
 *   const ctx = getCurrentContext(event);
 *   logger.info('Processing', { tenantId: ctx.tenantId, userId: ctx.userId });
 */

import { AsyncLocalStorage } from 'node:async_hooks';

export interface RequestContext {
    readonly tenantId: string;
    readonly userId: string;
    readonly email: string;
    readonly correlationId: string;
    readonly requestId: string;
    readonly teams: readonly string[];
    readonly permissions: readonly string[];
    readonly isAdmin: boolean;
    readonly sourceIp: string;
    readonly userAgent: string;
    readonly environment: string;
    readonly rawClaims: Record<string, unknown>;
}

const emptyContext: RequestContext = {
    tenantId: '',
    userId: '',
    email: '',
    correlationId: '',
    requestId: '',
    teams: [],
    permissions: [],
    isAdmin: false,
    sourceIp: '',
    userAgent: '',
    environment: '',
    rawClaims: {},
};

const storage = new AsyncLocalStorage<RequestContext>();

/**
 * Build a RequestContext from an API Gateway proxy event.
 *
 * Supports both Cognito authorizer (claims under authorizer.claims)
 * and custom Lambda authorizer (flat context under authorizer).
 */
export function getCurrentContext(
    event?: Record<string, unknown>,
): RequestContext {
    // If called without event, return the stored context
    if (!event) {
        return storage.getStore() ?? { ...emptyContext };
    }

    const requestContext = (event.requestContext ?? {}) as Record<string, unknown>;
    const authorizer = (requestContext.authorizer ?? {}) as Record<string, unknown>;
    const headers = (event.headers ?? {}) as Record<string, string>;

    // Case-insensitive header lookup
    const headersLower: Record<string, string> = {};
    for (const [k, v] of Object.entries(headers)) {
        headersLower[k.toLowerCase()] = v;
    }

    // Extract claims
    let claims: Record<string, unknown> = {};
    if ('claims' in authorizer) {
        claims = authorizer.claims as Record<string, unknown>;
    } else if ('jwt' in authorizer) {
        claims = ((authorizer.jwt as Record<string, unknown>)?.claims ?? {}) as Record<string, unknown>;
    } else {
        claims = { ...authorizer };
    }

    const tenantId = String(claims['custom:tenant_id'] ?? claims.tenantId ?? '');
    const userId = String(claims.sub ?? claims.userId ?? '');
    const email = String(claims.email ?? '');

    // Teams: the user's team ids in the active tenant (custom:teams, or the
    // custom authorizer's `teams` field). cognito:groups is never read: groups
    // are pool-wide names shared by every tenant.
    const teams = parseTeams(claims['custom:teams'] ?? claims.teams);

    // Parse permissions
    const permissionsRaw = String(claims['custom:permissions'] ?? claims.permissions ?? '');
    const permissions = permissionsRaw
        ? permissionsRaw.split(',').map((p) => p.trim()).filter(Boolean)
        : [];

    const correlationId = headersLower['x-correlation-id'] ?? crypto.randomUUID();
    const requestId = crypto.randomUUID();

    // Source IP
    const forwarded = headersLower['x-forwarded-for'] ?? '';
    let sourceIp = forwarded.split(',')[0]?.trim() ?? '';
    if (!sourceIp) {
        const identity = requestContext.identity as Record<string, unknown> | undefined;
        sourceIp = String(identity?.sourceIp ?? '');
    }

    // Tenant admin is a scope, never a team name.
    const isAdmin = permissions.includes('*:*');

    const ctx: RequestContext = {
        tenantId,
        userId,
        email,
        correlationId,
        requestId,
        teams,
        permissions,
        isAdmin,
        sourceIp,
        userAgent: headersLower['user-agent'] ?? '',
        environment: process.env.ENVIRONMENT ?? 'dev',
        rawClaims: claims,
    };

    return ctx;
}

function parseTeams(value: unknown): string[] {
    if (!value) return [];
    if (Array.isArray(value)) return value.map(String);
    if (typeof value === 'string') {
        const cleaned = value.replace(/^\[|\]$/g, '');
        return cleaned.split(',').map((g) => g.trim()).filter(Boolean);
    }
    return [];
}

/**
 * Set the request context for the current async scope.
 * Called by middleware.
 */
export function setRequestContext(ctx: RequestContext): void {
    // Note: AsyncLocalStorage.enterWith sets context for the current execution
    storage.enterWith(ctx);
}

/**
 * Clear the request context. Useful for testing.
 */
export function clearRequestContext(): void {
    storage.enterWith({ ...emptyContext });
}

/**
 * Run a callback within a request context scope.
 */
export function runWithContext<T>(ctx: RequestContext, fn: () => T): T {
    return storage.run(ctx, fn);
}
