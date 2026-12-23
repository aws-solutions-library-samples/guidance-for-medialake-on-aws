---
type: Domain Topic
title: Config platform settings
description: The system settings, onboarding state and policy, and tenant theme policy that the Config service stores, with who may read and write each.
status: draft
owners:
- media-platform
sources:
- id: config-system-settings-route
  title: backend/src/config/api/routes/system_settings.py
  resource: ../../../backend/src/config/api/routes/system_settings.py
- id: config-onboarding-route
  title: backend/src/config/api/routes/onboarding.py
  resource: ../../../backend/src/config/api/routes/onboarding.py
- id: config-theme-policy-route
  title: backend/src/config/api/routes/theme_policy.py
  resource: ../../../backend/src/config/api/routes/theme_policy.py
- id: config-repository
  title: backend/src/config/api/repository.py
  resource: ../../../backend/src/config/api/repository.py
- id: config-models
  title: backend/src/config/domain/models.py
  resource: ../../../backend/src/config/domain/models.py
- id: config-api-models
  title: backend/src/config/api/models.py
  resource: ../../../backend/src/config/api/models.py
- id: config-seeds
  title: layers/shared-utilities/python/shared_utilities/system_config_seeds.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/system_config_seeds.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Config platform settings

## Overview

The Config API stores six kinds of platform and tenant settings in the `config` table. They are
small records that the web application reads when it loads.

| Setting | Scope | Routes |
|---|---|---|
| System settings (the tenant-default feature catalog) | Deployment | `GET /config/system`, `PATCH /config/system` |
| Release flags (a stored on/off value per catalog flag) | Deployment | `POST /config/ofrep/v1/evaluate/flags`, `GET /config/release-flags`, `PATCH /config/release-flags` |
| System-setup onboarding state | Deployment | `GET /config/onboarding`, `PATCH /config/onboarding`, `POST /config/onboarding/reset` |
| Tenant onboarding policy | Tenant | `GET /config/onboarding/tenant`, `PUT /config/onboarding/tenant` |
| Theme policy | Tenant | `GET /config/theme-policy`, `PUT /config/theme-policy`, `GET /config/theme-runtime` |

```mermaid
erDiagram
    CONFIG_TABLE ||--o| SYSTEM_SETTINGS : "TENANT#default#SYSTEM_SETTINGS"
    CONFIG_TABLE ||--o| ONBOARDING_STATE : "SYSTEM#ONBOARDING"
    CONFIG_TABLE ||--o| ONBOARDING_POLICY : "TENANT#id"
    CONFIG_TABLE ||--o| THEME_POLICY : "TENANT#id"
    SYSTEM_SETTINGS {
        map tenant_defaults
        map release_flags
        string updated_by
        string updated_at
    }
    ONBOARDING_STATE {
        string status
        list completed_steps
        int version
        bool enabled
    }
    ONBOARDING_POLICY {
        bool enabled
        string updated_by
    }
    THEME_POLICY {
        string default_theme_id
        string default_color_mode
        list hidden_built_in_themes
        map branding
    }
```

The diagram shows each record kind and the partition key under which the service stores it. Every
record also has a sort key: `SETTINGS`, `STATE`, `ONBOARDING_POLICY` and
`THEME_POLICY`.

## Rules and behaviour

### System settings

- `GET /config/system` always reads the `default` tenant's record, whichever tenant the caller
  belongs to. It returns `buckets`, `tenantDefaults` and `defaultTenantId`.
- When no record exists, or when the read fails for any reason, the response carries the model
  defaults: `tenantDefaults.apiKeysEnabled` is `true`, `defaultTenantId` is
  `default` and every bucket name is an empty string. A read failure is logged and not reported
  to the caller. A stored record that still holds the removed `semantic_search` or
  `workflow_canvas` members is read without them. A record that still holds the old
  `feature_flags` map is read as having no tenant defaults of its own, so the model defaults apply
  until an administrator saves them again.
- `PATCH /config/system` accepts only `tenantDefaults`, holding `apiKeysEnabled`. Any other member,
  the old `featureFlags` and `apiKeys` and the removed `semanticSearch` and `workflowCanvas`
  included, is refused with a 400.
  It sets each supplied setting with its own update expression, so
  two administrators who change different settings do not overwrite each other. It first creates the
  record and its `tenant_defaults` map if they are absent, then records `updated_at` and
  `updated_by`, and returns the stored settings read back after the write. Unknown body fields
  are rejected.
- Bucket names and `defaultTenantId` are not writable through the API.

### Release flags

A release flag turns a whole feature on or off for every tenant and is deleted once the feature
is released. The list of flags is the catalog `contracts/release-flags/flags.json` (empty
today), mirrored in `shared_utilities.release_flags` and in the frontend. The Config service
stores only the values a platform admin has set, in the `release_flags` map of the same system
settings row (`TENANT#default#SYSTEM_SETTINGS`, `SETTINGS`), next to `tenant_defaults`.

- The stored value wins. When none is stored, or the stored value is not a boolean, or the key is
  not in the catalog, the catalog default applies. Flags are listed in catalog order. `reason` is
  `STATIC` for a stored value and `DEFAULT` otherwise, and `variant` is `on` or `off`.
- `POST /config/ofrep/v1/evaluate/flags` is OFREP bulk evaluation. Any signed-in user and any
  service by SigV4 may call it, so the edge permission is `None`. The body is raw OFREP
  (`{"flags": [...]}`, no `{data, meta}` envelope). The request context is ignored. The response
  carries an `ETag` of the flags array and `Cache-Control: no-store`, and a matching
  `If-None-Match` (weak, listed or `*`) gets `304` with no body. API Gateway CORS does not allow
  `If-None-Match` or expose `ETag` to other origins, so a browser on another origin never sends
  the validator and always gets the full body. A failed storage read raises, so a reader keeps its
  last good value instead of receiving the defaults.
- `GET /config/release-flags` returns the same entries in the standard envelope
  (`data.flags`).
- `PATCH /config/release-flags` takes `{"flags": {"<key>": true | false | null}}` with at
  least one key and no other member. `null` removes the stored value, which restores the catalog
  default. A key outside the catalog is a 400 and nothing is written. Each key is set or removed
  with its own update expression, like `PATCH /config/system`, and `updated_at` and `updated_by`
  are recorded from the request context. The response is read back after the write.
- Both admin routes have no edge permission. The handler requires `platform.config:update`
  through the same `_require_platform_admin` as `PATCH /config/system`, so a tenant admin's
  `*:*` is refused with a 403.
- For each key whose effective value or stored state changed, the service publishes one
  `ReleaseFlagChanged` event (`media-lake.config`, `tenant_id` `default`) with the key, old and
  new value, old and new source (`stored` or `default`) and the actor. A write that changes
  nothing publishes nothing. The audit service captures it with every other `media-lake.*` event.
  The event is the record of the flip: when the bus does not take it (after two tries), the
  service puts that flag back to its previous stored state and answers 503, or 500 if the
  put-back fails. The write also drops stored values whose key is not in the catalog.
- A service other than Config reads through `shared_utilities.release_flags`: a SigV4-signed
  `POST` to the OFREP route, a 60 second cache, and the last good answer or the catalog default
  when the call fails. The call is made as `release-flags-reader`, which the deploy binds every
  role of a stack that deploys after the API to, and it hands the same functions the API
  address, so a service needs no wiring of its own to read a flag. Procedure: [Release flags: add, flip, remove](../../runbooks/runbook-release-flags.md).

### System-setup onboarding state

One record for the whole deployment tracks the setup walkthrough for platform administrators.
`status` is `pending`, `completed` or `dismissed`. `completedSteps` is a list of step names,
`version` is an integer of at least 1 that is raised to show the walkthrough again, and `enabled`
is a deployment-wide switch for the welcome dialog and guided tours.

- `GET /config/onboarding` returns the state, or the default (`pending`, no steps, version 1,
  enabled) when no record exists or the read fails.
- `PATCH /config/onboarding` merges the supplied `status`, `completedSteps`, `version` and
  `enabled` into the current state and writes the whole record with an unconditional put. When
  the resulting `status` is `completed` or `dismissed`, the service sets `completedBy` to the
  caller and sets `completedAt` once; it keeps an existing `completedAt`. It always sets
  `updatedAt`.
- `POST /config/onboarding/reset` deletes the record, so the next read returns the default.

### Tenant onboarding policy

A tenant's policy has one flag, `enabled`. When it is `false`, no user of the tenant sees the
welcome dialog or first-visit tour offers; tours, the Setup page and the guide stay reachable on
request. The default is `true`.

- `GET /config/onboarding/tenant` is open to any authenticated user and returns the caller's
  tenant policy, or the default when none is stored or the read fails.
- `PUT /config/onboarding/tenant` takes `enabled` as a strict boolean, so `"yes"` and `1` are
  rejected. It always writes the caller's own tenant and records `updatedBy` and `updatedAt`.

### Theme policy

A tenant has one theme policy. It constrains which themes users may choose and supplies the
organization defaults and branding.

| Field | Default | Rule |
|---|---|---|
| `defaultThemeId` | `slate` | 1 to 128 characters. Not checked against the built-in list. |
| `defaultColorMode` | `dark` | `light` or `dark`. |
| `defaultReduceEffects` | `false` | Boolean. |
| `lockedPrimaryColor` | `null` | Any string, or `null`. No format check. |
| `hiddenBuiltInThemes` | empty | Each id must be one of the 14 built-in theme ids. |
| `branding` | all empty | `faviconUrl`, `smallLogoUrl`, `fullLogoUrl`, `logoAltText`, `orgDisplayName`. No URL check. |

The built-in ids are `classic`, `slate`, `mist`, `aurora`, `frost`, `obsidian`, `neon`, `waves`,
`silk`, `brutalist`, `catppuccin`, `tokyo-night`, `dracula` and `nord`.

- `GET /config/theme-policy` returns the caller's tenant policy with `tenantId`, or the defaults
  when none is stored or the read fails.
- `PUT /config/theme-policy` merges only the keys the body supplies. An explicit `null` for
  `lockedPrimaryColor` clears it. A supplied `branding` object replaces the stored branding as a
  whole, and a `null` branding resets every branding field. Unknown ids in `hiddenBuiltInThemes`
  return a validation error that names them.
- `GET /config/theme-runtime` returns `{ policy, themes }` for the caller's tenant. `policy` is
  the same document as `GET /config/theme-policy`. `themes` is always an empty list, because the
  service stores no administrator-defined themes.

## Interfaces

| Route | Edge permission | Handler check |
|---|---|---|
| `GET /config/system` | `config:read` | None. |
| `PATCH /config/system` | None | `platform.config:update` |
| `GET /config/onboarding` | None | None. |
| `PATCH /config/onboarding` | None | `platform.onboarding:update` |
| `POST /config/onboarding/reset` | None | `platform.onboarding:update` |
| `GET /config/onboarding/tenant` | None | None. |
| `PUT /config/onboarding/tenant` | `config:update` | None. |
| `GET /config/theme-policy` | `config:read` | None. |
| `PUT /config/theme-policy` | `config:update` | The caller must be a tenant administrator. |
| `GET /config/theme-runtime` | `config.themes:read` | None. |

A route with no edge permission accepts any authenticated caller at the edge. A tenant
administrator's `*:*` grant does not satisfy `platform.config:update` or
`platform.onboarding:update`; only the platform operators permission set holds them.

## Errors

| Status | Condition |
|---|---|
| 400 | The body has an unknown field, a wrong type, a `status` outside `pending`, `completed` and `dismissed`, a `version` below 1, a color mode outside `light` and `dark`, or an unknown built-in theme id. |
| 403 | A platform-plane write by a caller without the platform permission, or a theme policy write by a caller who is not a tenant administrator. The message is `platform operator privileges required` or `tenant administrator privileges required`. |

## Related

- [Overview](overview.md)
- [API](api.md)
- [Tenants](../tenants/overview.md)
- [Permissions](../permissions/overview.md)
