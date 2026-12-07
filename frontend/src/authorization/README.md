# Authorization — the affordance-parity framework

This module is the **single, shared way** the console decides what a user may
see and do. It is a CASL mirror of the backend authorization decision, built
from the user's access-token scopes. Every console surface gates through the
primitives exported here — no surface re-derives permissions from raw
claims/tokens or hand-rolls `scopes.includes(...)`.

## The one invariant that matters

> **This mirror is affordance-only. It is NEVER the enforcement boundary.**

- It derives from the **same access-token scopes** (`custom:permissions`) and
  the **same platform carve-out** the server enforces
  (`backend/src/auth/custom_authorizer/permissions.py` → `permission_granted`,
  pinned to `SCHEMA_VERSION = 1`).
- Its only job is affordance: offer only the actions the server would permit, so
  the user is never handed an action that just gets rejected.
- The `api` client (`@/shared/api`, ky) always carries the access token to API
  Gateway, where the **Custom Authorizer** is the sole,
  authoritative decision point.
- **Removing / bypassing / staling any gate here changes only the UI — it never
  grants access.** The server stays fail-closed.

Because the mirror must never **over-grant** relative to the backend matcher,
that one-way contract is locked by a test:
[`__tests__/backendParity.test.ts`](./__tests__/backendParity.test.ts) encodes
the backend `permission_granted` / `matches_resource` semantics as a TS oracle
and fails if the mirror ever allows a capability the backend would deny. A
backend `SCHEMA_VERSION` bump requires re-checking that oracle.

## How scopes become abilities

```
custom:permissions (access token, comma-separated resource[.sub]:action)
  → mapAuthUserToMediaLakeUser        (mappers/mapAuthUser.ts — the ONLY claim decoder)
  → PermissionBridge / PermissionProvider  (reactive re-map on user/token change)
  → defineAllRules → definePermissionSetRules  (rules/ — the scope→can() translator)
  → CASL AppAbility (ability.ts)
  → usePermission / PermissionGate / RequirePermission / <Can> / domain hooks
```

`definePermissionSetRules` is the mirror of `permission_granted`. Business
invariants (asset-status guards, self-escalation guards) live in the separate
`rules/*.restrictions.ts` modules as `cannot(...)` UX guards — they are NOT the
permit boundary.

## The platform carve-out

The **platform plane** (`platform`, `platform.tenants`, `platform.members` →
subjects `Platform`, `PlatformTenant`, `PlatformMember`) is distinct from tenant
resources (e.g. the tenant resource `tenants` → subject `Tenant`).

- A **tenant** super-admin (`*:*`) manages the whole tenant plane but is denied
  **every** platform-plane affordance — a bare `*` resource never satisfies a
  `platform.*` requirement (mirrors `permissions.py:236-237`).
- Only an **explicit** `platform.*` scope (`platform.*:*`,
  `platform.tenants:read`, …) unlocks a platform surface.
- Platform console surfaces therefore gate on the **platform plane**
  (`subject="Platform"`), never on `subject="Tenant"`.

## Which primitive when

| Need                                                | Primitive                                                                                            | Behavior                                                                            |
| --------------------------------------------------- | ---------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------- |
| Hide a control when the capability is absent        | `<PermissionGate action subject>`                                                                    | Renders children only when allowed; `showFallback` + `fallback` for an alternative. |
| Keep a control visible but disabled (with a reason) | `<PermissionGate ... passThrough>{(allowed) => <Button isDisabled={!allowed}/>}`                     | Render-prop hands you `allowed`; pair with a `Tooltip` for the reason.              |
| Guard a whole page / section                        | `<RequirePermission action subject redirectTo? accessDenied?>`                                       | Redirects or renders an i18n access-denied panel.                                   |
| Imperative check in logic                           | `usePermission().can / cannot / hasScope`                                                            | Booleans; `hasScope` is the sanctioned raw-scope read.                              |
| Declarative check in JSX                            | `<Can I="…" a="…">`                                                                                  | Bound to the ability context.                                                       |
| Domain-specific checks                              | `useAssetPermissions` / `useCollectionPermissions` / `useWorkflowPermissions` / `useTeamPermissions` | Pre-computed `canX` booleans + instance checks.                                     |

**Rule of thumb:** hide for an absent capability; disable + tooltip when the
affordance should stay visible with a reason; route-guard for whole pages.

## Convention (enforced)

New or migrated console surfaces MUST consume the primitives above. A source-scan
guardrail — [`__tests__/gatingGuardrail.test.ts`](./__tests__/gatingGuardrail.test.ts)
— fails if any file **outside** `frontend/src/authorization/`:

1. decodes `custom:permissions`,
2. builds its own CASL ability (`AbilityBuilder` / `createMongoAbility` /
   `defineAllRules` / `definePermissionSetRules`), or
3. gates on raw scopes (`.scopes.includes(...)` / `.scopes.some(...)`).

The sanctioned decode/parse sites (`mapAuthUser`, the rule translator) live
inside this module; `usePermission().hasScope` is the sanctioned scope read.

## Follow-ups (out of scope here)

- Auto-derive `RESOURCE_TO_SUBJECT` (`utils/permissionMapping.ts`) from the
  capability registry instead of hand-maintaining it (parity is locked
  by a test today, not codegen).
