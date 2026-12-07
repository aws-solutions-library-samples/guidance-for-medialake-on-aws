---
type: Domain Topic
title: Dashboard layouts and widget definitions
description: The widget definition catalog, the size rules it sets, and the validation that every dashboard write passes.
status: draft
owners:
- media-platform
sources:
- id: dashboard-services
  title: backend/src/dashboard/domain/services.py
  resource: ../../../backend/src/dashboard/domain/services.py
- id: dashboard-models
  title: backend/src/dashboard/domain/models.py
  resource: ../../../backend/src/dashboard/domain/models.py
- id: dashboard-definitions-routes
  title: backend/src/dashboard/api/routes/definitions.py
  resource: ../../../backend/src/dashboard/api/routes/definitions.py
- id: dashboard-routes
  title: backend/src/dashboard/api/routes/dashboards.py
  resource: ../../../backend/src/dashboard/api/routes/dashboards.py
- id: seed-definitions
  title: infra/custom_resources/seed_dashboard/definitions.json
  resource: ../../../infra/custom_resources/seed_dashboard/definitions.json
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Dashboard layouts and widget definitions

## Overview

A dashboard is a list of widgets and three layouts. Every write of a personal dashboard, the
tenant standard or the platform default passes the same validation. The size bounds it applies
come from the widget definition catalog, which a platform administrator can change at any time.

## Rules and behaviour

### Widgets and layouts

A widget has an `id`, a `type` and a `config` object. The service treats `config` as opaque user
data: it measures its size and returns its keys unchanged, with no case conversion.

A layout holds a list of items for each of the breakpoints `lg`, `md` and `sm`. An item has `i`
(the widget identifier), `x`, `y`, `w`, `h` and the optional `minW`, `minH`, `maxW` and `maxH`.
The grid has 12 columns at `lg`, 6 at `md` and 1 at `sm`.

### Validation

Validation runs before every write of widgets and layouts, in this order.

1. More than 20 widgets returns `MAX_WIDGETS_EXCEEDED` at once.
2. For each widget, a `type` with no widget definition adds an error for `widgets[i].type`, and a
   `config` larger than 4,096 bytes as serialized JSON adds an error for `widgets[i].config`.
3. For each layout item whose widget has a known type, the height must lie within the type's
   minimum and maximum height at every breakpoint. The width must lie within the type's minimum
   and maximum width at a breakpoint that has at least as many columns as the minimum width, so
   the one-column `sm` breakpoint accepts any width for a widget whose minimum width exceeds 1.
   Layout items that name no widget, or a widget of unknown type, are not checked.
4. The widgets and layouts together, serialized as JSON, must not exceed 32,768 bytes.

When any check in steps 2 to 4 fails, the route returns `INVALID_LAYOUT` with the message
`field: message` for each error joined by semicolons, and a `details` list of `field` and
`message` pairs. The widget identifiers are not required to be unique.

### Size rules

The size bounds of each widget type come from the catalog. The route reads every widget definition
record and builds the bounds from `default_size`, `min_size` and `max_size`. A malformed
definition is skipped with a warning. When the read fails or yields no usable definition, the
service uses the built-in table below. The built-in table is not merged with the catalog: once
the catalog has one usable definition, only catalog types are valid.

| Widget type | Default (w × h) | Minimum | Maximum |
|---|---|---|---|
| `favorites` | 6 × 4 | 3 × 2 | 12 × 8 |
| `my-collections` | 6 × 4 | 3 × 2 | 12 × 8 |
| `shared-collections` | 6 × 4 | 3 × 2 | 12 × 8 |
| `recent-assets` | 12 × 4 | 4 × 2 | 12 × 8 |
| `workflow-status` | 6 × 4 | 4 × 2 | 12 × 6 |

A definition whose `available` flag is `false` still counts for validation, so a dashboard that
already holds the widget stays valid.

### Widget definition catalog

Field names below are the stored attribute names. Responses return them in camelCase, and
requests accept either spelling.

`GET /dashboards/widgets/definitions` returns `{ "items": [...] }`. It omits a definition whose
`available` flag is `false`, and a definition with a `data_source_permission` that the caller does
not hold. A definition with no `data_source_permission` is visible to every caller.

`PUT /dashboards/widgets/definitions/{widget_type}` creates or replaces a definition. It requires
`platform.dashboards:manage`, which the handler checks in addition to the route permission, and
returns the stored record. The definition has no version and no history.

| Field | Rule |
|---|---|
| `title` | Required, 1 to 255 characters. |
| `description` | Up to 1,000 characters, default empty. |
| `icon` | Up to 100 characters, default empty. |
| `default_size`, `min_size`, `max_size` | Required. `w` is 1 to 12, `h` is at least 1. |
| Size order | `min_size` must not exceed `default_size`, and `default_size` must not exceed `max_size`, in both dimensions. |
| `config_schema`, `filter_schema`, `default_config` | Objects, default empty. |
| `data_source_permission` | Optional permission name. |
| `available` | Boolean, default `true`. |

### Seeded definitions

The deploy-time seed creates these definitions; see [governance](governance.md) for how the seed
reconciles with later changes.

| Widget type | Title | Default | Minimum | Maximum | Data source permission |
|---|---|---|---|---|---|
| `favorites` | Favorites | 6 × 5 | 3 × 2 | 12 × 8 | None |
| `recent-assets` | Recently Ingested | 12 × 5 | 4 × 2 | 12 × 8 | `search:read` |
| `workflow-status` | Workflow Status | 6 × 5 | 4 × 2 | 12 × 6 | `pipelines.executions:list` |
| `my-collections` | My Collections | 6 × 4 | 3 × 2 | 12 × 8 | `collections:list` |
| `shared-collections` | Shared Collections | 6 × 4 | 3 × 2 | 12 × 8 | `collections:list` |
| `my-recent-assets` | My Recent Assets | 6 × 5 | 3 × 2 | 12 × 8 | None |
| `my-reviews` | My Reviews | 6 × 4 | 4 × 2 | 12 × 8 | `reviews:read` |

## Interfaces

| Route | Permission |
|---|---|
| `GET /dashboards/widgets/definitions` | `dashboards:read` |
| `PUT /dashboards/widgets/definitions/{widget_type}` | `platform.dashboards:manage` |

Dashboard writes call the validation; see [API](api.md) for the routes.

## Errors

| Code | Status | Condition |
|---|---|---|
| `MAX_WIDGETS_EXCEEDED` | 400 | A dashboard has more than 20 widgets. |
| `INVALID_LAYOUT` | 400 | A widget type is unknown, a size is out of bounds, or a size limit in bytes is exceeded. |
| `FORBIDDEN` | 403 | A caller without `platform.dashboards:manage` writes a widget definition. |
| `VALIDATION_ERROR` | 400 | A widget definition has a missing or out-of-range field. |

## Limits

| Limit | Value |
|---|---|
| Widgets per dashboard | 20 |
| Serialized `config` of one widget | 4,096 bytes |
| Serialized widgets and layouts of one dashboard | 32,768 bytes |
| Grid columns | 12 at `lg`, 6 at `md`, 1 at `sm` |
| Widget definition title | 255 characters |

## Related

- [Personal dashboards](personal-dashboards.md)
- [Governance](governance.md)
- [Overview](overview.md)
