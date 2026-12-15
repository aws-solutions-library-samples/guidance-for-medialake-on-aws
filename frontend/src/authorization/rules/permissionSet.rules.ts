import type { AbilityBuilder } from '@casl/ability';
import type { AppAbility, MediaLakeUser } from '../types';
import type { Action } from '../constants';
import { PLATFORM_PLANE_SUBJECTS } from '../constants';
import { subjectsForResource, isPlatformResource } from '../utils/permissionMapping';

/**
 * Defines CASL rules from the user's permission scopes.
 *
 * This is the primary grant source — all `can()` rules derive from the backend
 * permission strings in `user.scopes`. It is an **affordance-only mirror**: it
 * reproduces the backend matcher (`backend/src/auth/custom_authorizer/permissions.py`,
 * `permission_granted` / `matches_resource`, pinned to `SCHEMA_VERSION = 1`) so
 * the UI offers only actions the server would permit. It is NEVER the
 * enforcement boundary — see the module docstring in `ability.ts` and the
 * backend-parity guardrail (`__tests__/backendParity.test.ts`).
 *
 * ## The platform carve-out (mirrors permissions.py:220-246)
 *
 * The backend has **no** `*:* → allow-all` shortcut, and a bare `*` resource
 * wildcard NEVER satisfies a `platform`-namespaced requirement — only an
 * explicit `platform.*` / `platform.<domain>` grant may. We reproduce that in
 * three phases so a tenant super-admin (`*:*`) can manage every tenant-plane
 * subject yet is denied the entire platform plane, while a real platform admin
 * (`platform.*:*`) still sees the platform console:
 *
 *  1. **Grants** — author every non-platform grant (tenant-scoped) and the
 *     `*` resource wildcard (`can('manage'|action, 'all')`, unconditional, as
 *     before). Platform-namespaced grants are deferred to the re-grant step. We record
 *     whether a **bare `*` resource** wildcard was present.
 *  2. **Carve-out** — if a bare `*` wildcard was present, author an
 *     unconditional `cannot('manage', S)` for every platform-plane subject.
 *     CASL `manage` is the action-wildcard, so this subtracts *all* actions on
 *     the platform plane (including a `*:read`-style read).
 *  3. **Re-grant** — author explicit platform-namespaced grants LAST and
 *     unconditionally, so (by CASL last-matching-rule-wins) a real `platform.*`
 *     grant overrides the carve-out. When no bare `*` was present,
 *     the carve-out is skipped and this is simply the platform grant.
 *
 * The carve-out lives INSIDE this translator (not a restriction module) so it
 * survives the `*:*` short-circuit in `rules/index.ts` that skips the separate
 * business-invariant restriction modules.
 */
export function definePermissionSetRules(
  builder: AbilityBuilder<AppAbility>,
  user: MediaLakeUser
): void {
  if (!user.scopes || user.scopes.length === 0) return;

  const conditions = { tenantId: user.tenantId };
  let sawBareResourceWildcard = false;

  // ── Pass 1: non-platform grants (+ the `*` resource wildcard) ──
  for (const perm of user.scopes) {
    const colonIdx = perm.indexOf(':');
    if (colonIdx === -1) continue;
    const resource = perm.substring(0, colonIdx);
    const action = perm.substring(colonIdx + 1);
    // A `*` action maps to CASL `manage` (the action-wildcard). Any concrete
    // action maps to itself.
    const caslAction = (action === '*' ? 'manage' : action) as Action;

    // Bare `*` resource wildcard: grants across ALL subjects (CASL `all`),
    // unconditionally — mirrors the pre-existing `*:*` behavior. The platform
    // plane is subtracted in the carve-out (a `*` never satisfies platform).
    if (resource === '*') {
      sawBareResourceWildcard = true;
      builder.can(caslAction, 'all');
      continue;
    }

    // Defer platform-namespaced grants to the re-grant step (after the carve-out).
    if (isPlatformResource(resource)) continue;

    for (const subject of subjectsForResource(resource)) {
      builder.can(caslAction, subject, conditions);
    }
  }

  // ── Pass 2: carve-out — a bare `*` never satisfies the platform plane ──
  if (sawBareResourceWildcard) {
    for (const subject of PLATFORM_PLANE_SUBJECTS) {
      // Unconditional `cannot('manage', ...)` denies every action on the
      // subject. Authored after the grants step's `can('manage', 'all')`, so it wins.
      builder.cannot('manage', subject);
    }
  }

  // ── Pass 3: explicit platform grants LAST (override the carve-out) ──
  for (const perm of user.scopes) {
    const colonIdx = perm.indexOf(':');
    if (colonIdx === -1) continue;
    const resource = perm.substring(0, colonIdx);
    if (resource === '*' || !isPlatformResource(resource)) continue;
    const action = perm.substring(colonIdx + 1);
    const caslAction = (action === '*' ? 'manage' : action) as Action;

    // Platform administration is cross-tenant; platform grants are
    // unconditional so they cleanly override the unconditional carve-out
    // (CASL last-matching-rule-wins, no conditional-vs-unconditional ambiguity).
    for (const subject of subjectsForResource(resource)) {
      builder.can(caslAction, subject);
    }
  }
}
