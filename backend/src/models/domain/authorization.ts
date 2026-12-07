/**
 * Caller authorization for the Models Service.
 *
 * The Media Lake platform authorizes via **permission-set RBAC**: callers carry
 * `resource:action` scope strings (the `custom:permissions` JWT claim, surfaced
 * on `RequestContext.permissions`). This module mirrors the shared Python
 * authority `shared_utilities.permissions.permission_granted` so the Models
 * Service can gate its management endpoints with the same semantics.
 *
 * The vocabulary used here — `models:invoke` and `models.aliases:*` — is
 * registered in `shared_utilities.permissions` (and the custom-authorizer copy)
 * so permission sets can grant it and `validate_permission_string` accepts it.
 *
 * NOTE: there is no Cedar / Amazon Verified Permissions engine in the platform
 * today; "Cedar" is a design-doc concept. Authorization is the permission-set
 * model implemented here and in the shared registry.
 *
 * Model **invocation** authorization-against-the-resolved-provider-model is
 * handled separately by `validateModelPolicy` (policy-checker.ts), which runs
 * after resolution on `${providerId}/${providerModelId}` and therefore applies
 * identically to alias, passthrough, and direct references.
 */

/** Permission strings owned by the Models Service (kept in sync with the registry). */
export const MODEL_PERMISSIONS = {
    INVOKE: 'models:invoke',
    ALIAS_CREATE: 'models.aliases:create',
    ALIAS_READ: 'models.aliases:read',
    ALIAS_LIST: 'models.aliases:list',
    ALIAS_UPDATE: 'models.aliases:update',
    ALIAS_DELETE: 'models.aliases:delete',
} as const;

/** The caller identity + scopes needed for an authorization decision. */
export interface Caller {
    readonly userId: string;
    readonly isAdmin: boolean;
    readonly permissions: readonly string[];
}

/** Split a permission string into `[resource, action]` on the first colon. */
function splitFirst(perm: string): [string, string] {
    const idx = perm.indexOf(':');
    return [perm.slice(0, idx), perm.slice(idx + 1)];
}

/**
 * Does a permission-resource pattern match a target resource?
 *
 * Mirrors `shared_utilities.permissions.matches_resource`:
 * 1. global wildcard `*` matches any target;
 * 2. exact match;
 * 3. hierarchy wildcard `prefix.*` matches `prefix` and any `prefix.<child>`.
 */
function matchesResource(scopeResource: string, target: string): boolean {
    if (scopeResource === '*') return true;
    if (scopeResource === target) return true;
    if (scopeResource.endsWith('.*')) {
        const prefix = scopeResource.slice(0, -2);
        if (target === prefix) return true;
        if (target.startsWith(`${prefix}.`)) return true;
    }
    return false;
}

/**
 * Returns true iff `grantedScopes` satisfies `required` (in `resource:action`
 * form). Mirrors `shared_utilities.permissions.permission_granted`, including
 * the platform carve-out: a `*` resource wildcard never grants a
 * `platform`-namespaced permission. Models scopes are non-platform, so a tenant
 * `*:*` does grant them.
 */
export function permissionGranted(grantedScopes: readonly string[], required: string): boolean {
    if (!required || !required.includes(':')) return false;

    const [requiredResource, requiredAction] = splitFirst(required);
    const requiredIsPlatform =
        requiredResource === 'platform' || requiredResource.startsWith('platform.');

    for (const scope of grantedScopes) {
        if (!scope || !scope.includes(':')) continue;
        const [scopeResource, scopeAction] = splitFirst(scope);

        // Platform carve-out: a bare `*` resource must not match platform targets.
        if (requiredIsPlatform && scopeResource === '*') continue;

        // Action must match exactly or be the action wildcard.
        if (scopeAction !== requiredAction && scopeAction !== '*') continue;

        if (matchesResource(scopeResource, requiredResource)) return true;
    }
    return false;
}

/**
 * Authorize a caller for `required`. Evaluation order:
 *
 * 1. **Service/internal principals** — a caller with no Cognito `userId` (e.g. a
 *    pipeline node calling via SigV4/IAM) is authorized at the API Gateway by an
 *    `execute-api:Invoke` IAM policy, so it bypasses the user-scope gate.
 * 2. **Admins** — a tenant `*:*` holder or an admin-team member bypasses.
 * 3. Otherwise the caller must hold `required` among its scopes.
 */
export function isAuthorized(caller: Caller, required: string): boolean {
    if (!caller.userId) return true; // IAM/service principal — gateway-authorized
    if (caller.isAdmin) return true; // admin bypass
    return permissionGranted(caller.permissions ?? [], required);
}
