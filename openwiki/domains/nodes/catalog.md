---
type: Domain Topic
title: Nodes catalog
description: How the Nodes service stores node definitions and versions, derives configuration
  schemas, lists and searches nodes, validates configuration, reports updates and retires versions.
status: draft
owners:
- media-platform
sources:
- id: nodes-models
  title: backend/src/nodes/domain/models.py
  resource: ../../../backend/src/nodes/domain/models.py
- id: nodes-parameters
  title: layers/shared-utilities/python/shared_utilities/parameters.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/parameters.py
- id: nodes-handles
  title: backend/src/nodes/domain/handles.py
  resource: ../../../backend/src/nodes/domain/handles.py
- id: nodes-asset-contract
  title: backend/src/nodes/domain/asset_contract.py
  resource: ../../../backend/src/nodes/domain/asset_contract.py
- id: nodes-validation
  title: backend/src/nodes/domain/validation.py
  resource: ../../../backend/src/nodes/domain/validation.py
- id: nodes-update-availability
  title: backend/src/nodes/domain/update_availability.py
  resource: ../../../backend/src/nodes/domain/update_availability.py
- id: nodes-repositories
  title: backend/src/nodes/infra/repositories.py
  resource: ../../../backend/src/nodes/infra/repositories.py
- id: nodes-search-gateway
  title: backend/src/nodes/infra/search_gateway.py
  resource: ../../../backend/src/nodes/infra/search_gateway.py
- id: nodes-api-routes
  title: backend/src/nodes/api/routes
  resource: ../../../backend/src/nodes/api/routes
- id: nodes-field-option-clients
  title: backend/src/nodes/api
  resource: ../../../backend/src/nodes/api
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Nodes catalog

## Overview

The catalog holds one definition per node and one record per released version of that node. A
definition is the summary the node palette lists. A version is the full record that the pipeline
canvas and the pipeline compiler read: handles, parameters, the generated configuration schema,
compute sizing, the asset contract, release provenance and deprecation state. Nearly all catalog
content arrives through the seeder (see [seeding](seeding.md)); the write routes cover the
cases where a platform administrator edits the catalog directly.

## Rules and behaviour

### Identity and versions

- A `nodeId` matches `^[a-z][a-z0-9-]*[a-z0-9]$`. A version matches `^\d+\.\d+\.\d+$`.
- The definition record stores `latest_version`. `GET /nodes/{nodeId}` returns the version that
  pointer names. `GET /nodes/{nodeId}/versions` returns every version, ordered by sort key in
  descending order. The order is lexicographic, so `1.9.0` is listed before `1.10.0`.
- A version row is written once. `POST /nodes/{nodeId}/versions` fails with `NODE_008_VERSION_EXISTS`
  when the version exists.
- `POST /nodes/{nodeId}/versions` moves `latest_version` to the new version unless the request sets
  `promote` to `false`. The route does not compare the new version with the current latest, and a
  promoted version re-indexes the node.
- Request bodies of `POST /nodes` and `POST /nodes/{nodeId}/versions` refuse unknown keys.

A version row also stores `write_scope` and `map_compatible` (eligibility for the Map processor),
`lineage`, `layers`, `deterministic`, `allow_reuse` and `code_package_digest` (the reuse identity),
`build`, `iam_policy`, `migration_from`, `sections`, `summary` and `max_retries`. The version
response returns only part of them. A version created through `POST /nodes` or
`POST /nodes/{nodeId}/versions` cannot carry `consumes`, `layers`, `lineage`, `write_scope`,
`map_compatible`, `summary` or `sections`, because both request bodies refuse unknown keys and do
not define them.

### Writing the catalog

- Creating a node, creating a version, updating a node and deleting a node require
  `platform.nodes:manage`. A caller without it receives `403` `NODE_009_ADMIN_REQUIRED`.
- `POST /nodes` writes the definition with a conditional put, then writes the first version. An
  existing `nodeId` fails with `NODE_007_ALREADY_EXISTS`. The route then indexes the node and
  publishes `NodeCreated`.
- `PATCH /nodes/{nodeId}` changes `title`, `description`, `icon`, `deprecated`,
  `deprecationMessage` and `tags` of the definition. A body with none of them returns the current
  definition. The route re-indexes the node and publishes `NodeUpdated`.
- `DELETE /nodes/{nodeId}` deletes the definition and every version row, removes the search
  document and publishes `NodeDeleted` with the deleted versions and the `force` flag.
  - Without `force`, the route counts deployed pipelines whose configuration contains the node id,
    by scanning every page of the pipelines table. A count above zero fails with
    `409` `NODE_010_IN_USE`, and the error carries the count.
  - When the count cannot be determined (the pipelines table name is not configured, or a read
    fails), the route fails closed with `503` `NODE_011_USAGE_CHECK_UNAVAILABLE`.
  - `force=true` (also `1` or `yes`) skips the check.
  - The scan matches the node id as a substring of the configuration, so an id that is a prefix or
    part of another id can be counted for both.

### Deprecation and retirement

- Deprecation exists at two levels. The definition carries `deprecated` and `deprecation_message`,
  set through `PATCH /nodes/{nodeId}`. A version carries `deprecated`, `deprecation_message` and
  `replaced_by`, set by retirement (see [seeding](seeding.md#retirement)).
- The seeder clears a definition-level deprecation when it processes the node again.
- Version responses overlay the definition: when the definition is deprecated, every version
  response reports `deprecated: true`, and the message is the version's own when it has one and
  the definition's otherwise.
- `GET /nodes` hides deprecated definitions unless the query parameter `include_deprecated` (or
  `deprecated`) is `true`. The route does not read the camelCase spelling `includeDeprecated`,
  which the preset and block routes use.
- A retired version is deprecated and names its replacement in `replacedBy`. The Pipelines service
  skips deprecated versions when it resolves a version range, so a `~` range resolves to the
  replacement patch. See [Pipelines](../pipelines/overview.md).

### Listing and search

`GET /nodes` reads the `nodes` OpenSearch index, not the table.

- `search` runs a `multi_match` query over `title` (weight 3), `description` (weight 2) and `tags`,
  with automatic fuzziness.
- `category` filters on an exact category. An unknown category fails with `400`
  `NODE_005_INVALID_CATEGORY`.
- Results sort by title, then by node id. The page size is `pageSize` (alias `page_size`), 50 by
  default and at most 100. The cursor is the previous page's last sort values, base64-encoded, and
  is sent as `cursor` (alias `next_cursor`).
- A value below 1 or a non-integer page size fails with a `400` validation error.

### Node configuration

A node declares each configuration value once, as a parameter. Everything else derives from the
parameters. The parameter model is shared with the connectors service and lives in the shared
utilities layer (`shared_utilities.parameters`), not in the nodes service.

- **Parameter types** form a closed set: `text`, `textarea`, `number`, `slider`, `boolean`,
  `select`, `multiselect`, `json`, `array`, `keyvalue`, `prompt_slots`, `group`, `code`, `color`,
  `file`, `variable`, and the reference kinds `model_reference`, `prompt_reference`,
  `agent_reference`, `integration_reference`, `representation_type`, `canvas_node_reference` and
  `conditional_branch_rules`.
- **Input mode** is `config` (a form control, the default), `wired` (the value arrives on the
  payload through an expression, with no form control) or `either`. Every parameter appears in the
  schema whatever its mode.
- **Configuration schema.** `generate_config_schema` builds a JSON Schema object with one property
  per parameter, `description` and `default` copied from the parameter, and a `required` list of
  the parameters marked `required`. A parameter with `allow_expression` widens its type with
  `string`, so an expression validates. A parameter with `value_schema` replaces the derived value
  schema. The schema is stored on the version row as `config_schema`.
- **Validation of the parameter list.** Names are unique within a list, a `group` needs children,
  a `select` or `multiselect` needs `options` or `options_source`, a `slider` needs `min` and
  `max`, and `required` cannot combine with `required_when`.
- **Defaults.** `default_values` is the map of parameter name to default for the parameters that
  declare one. The synthesized preset named `Default` reads it; see [presets](presets.md).

- **Shared asset-target settings.** The asset nodes declare the same four parameters: `items`
  (`json`, wired or typed), `scope` (`select`: `asset` or `representations`), `purposes`
  (`representation_type`, a multiselect shown for `representations`) and `representation_ids`
  (`array`, wired). The rules are in
  [node behaviours](../pipelines/node-behaviours.md#asset-service-nodes).

### Validating a configuration

`POST /nodes/{nodeId}/validate` takes `version`, `configuration` and `partial`.

- The route validates against the version's `config_schema` with a JSON Schema draft 7 validator.
- With `partial: true`, the route removes every `required` keyword at every depth before
  validating, so a configuration that sets a subset of fields passes when the fields it sets are
  valid.
- The response is `valid` plus a list of errors sorted by path. Each error has `field` (the dotted
  path, or `$` for the root), `message` and a `code`.

| Schema keyword | Error `code` |
|---|---|
| `required` | `REQUIRED` |
| `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum` | `OUT_OF_RANGE` |
| `minLength` | `TOO_SHORT` |
| `maxLength` | `TOO_LONG` |
| `pattern` | `PATTERN_MISMATCH` |
| `enum` | `INVALID_OPTION` |
| `additionalProperties` | `UNKNOWN_FIELD` |
| `maxItems` | `TOO_MANY_SELECTIONS` |
| Any other keyword, and `type` | `INVALID_TYPE` |

### Handles

A handle is an input or output port. It declares one or more `kinds` from a closed set and an
optional `shape`.

- The kinds are `trigger`, `media`, `image`, `video`, `audio`, `text`, `data`, `reference`, `job`,
  `error` and `any`. The first kind is the primary kind.
- Two kinds connect when they are equal. `trigger` and `error` connect only to themselves, and may
  not be combined with another kind. `any` connects to every other kind. `media` connects to
  `image`, `video` and `audio` in both directions.
- When both handles declare a `shape`, the shapes must be equal.
- An output declares `output_schema`, the list of fields a downstream node may reference under
  `{{nodes.<alias>.output.…}}`. A `trigger` or `error` handle carries no payload and declares none.
- The `types` list on a handle is derived from `kinds` and `shape`. A manifest does not author it.

### Asset contract

A node version declares what it needs from the run's subject asset (`consumes`) and what it writes
back (`produces`).

- `consumes.subject` is `required`, `optional` or `none`. A node with a subject requirement lists
  the purposes it accepts, most preferred first, spelled `type/subtype` or as a bare `type`. A node
  with `none` lists no purposes.
- `consumes.components` is `primary` (the entry-point component) or `all`.
- `produces.target` is `new_representation` or `existing_representation`.
- The version response returns `consumes`, so the canvas can offer `{{subject.*}}` references on
  nodes that declare a subject.

### Compute and sizing

A version stores its `compute` block as declared. The version response returns it resolved: the
node's own sizing and what a step may choose. A node whose execution pattern runs no node code has
no `compute` block, and a `compute` block must agree with the execution pattern.

### Update availability

Two routes answer "is a newer version of this node available".

`POST /nodes/update-availability` takes a list of `{nodeId, version}` references and returns one
answer per distinct reference, keyed `{nodeId}@{version}` and carrying `nodeId` and `ref`.

| Condition | Answer |
|---|---|
| The node is not in the catalog | `no_lineage` |
| The latest version is strictly newer than the pinned version | `update_available`, with `latestVersion`, `hasBreakingChanges` and a `node_version_bump` remedy that suggests the latest version and carries the target version's `migration_from` |
| The pinned version is not older than the latest and the node is deprecated | `current`, with `deprecated: true`, the deprecation message and a `node_version_bump` remedy |
| Otherwise | `current` |

A change of major version is breaking. A version that cannot be parsed never compares as newer.

`POST /nodes/check-updates` takes the same references with `node_id` and `version` keys and returns
the list of nodes that need attention: nodes whose latest version differs from the pinned version,
or that are deprecated. Each item reports `hasBreakingChanges` (a major change), the deprecation
fields and a `suggestedVersion` (the latest version, when the node is deprecated and the latest
differs from the pinned version). References whose node does not exist are skipped.

### Field options

`GET /nodes/field-options?source=<source>` returns `{id, name}` options for a node form field.
The source is one of `connectors`, `queues`, `sfn_targets`, `teams` or `users`. Any other value
fails with `400` `NODE_006_INVALID_OPTIONS_SOURCE`.

- The Nodes function's role is granted `execute-api:Invoke` on four routes only: the connectors list, the state-machine targets and their candidates, and the review queues. A failed call yields an empty list, so a source whose route is outside that grant returns no options.
- Each source is read from the owning service's API with a signed request made under the Nodes
  function's role, identifying the caller as the `nodes-api` service and forwarding the caller's
  tenant. The caller needs only `nodes:read`.
- Every call has a 10-second timeout. A failed call, an unset API base URL or missing credentials
  produces an empty option list, not an error.
- `connectors` reads up to 100 connectors. `teams`, `users` and `queues` read pages of 100 and
  stop after 10 pages.
- `sfn_targets` merges two reads: the state machines of the account that have no registration, and
  the registered targets. A registered target is authoritative on collision, and a target whose
  status is not `active` is omitted. Options sort by name without regard to case.

### Response conventions

- Responses use camelCase. The `configSchema`, `valueSchema`, `default`, `translations` and
  `readmeTranslations` subtrees of node version responses, and the `configuration` subtree of
  preset and block responses, are returned verbatim, because their keys are manifest field names.
- Node list items carry `summary`, `summaryTranslations` (the title, summary, description and port
  text of each locale), `latestVersion`, `deprecated`, `executionPattern`, `tags` and
  `connections`.
- A node version response carries the stored fields, the release provenance (`releasedAt`,
  `releaseNotes`, `changeKind`, `breaking`), `readmeMarkdown` and `readmeTranslations` from the
  definition, and `consumes`.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> published : seed or POST versions
    published --> deprecated : retirement, or node PATCH deprecated true
    deprecated --> published : retirement removed, or node PATCH deprecated false
    published --> [*] : DELETE node
    deprecated --> [*] : DELETE node
```

The diagram shows the states of a node version as clients see them and the actions that move it
between them.

| Transition | Cause |
|---|---|
| Version to `published` | The seeder writes the row, or `POST /nodes/{nodeId}/versions` creates it. |
| `published` to `deprecated` | The version is listed in the retirement list, or the definition is deprecated through `PATCH`. |
| `deprecated` to `published` | The retirement entry is removed and the seeder runs, which clears only rows that carry `replaced_by`, or the definition's deprecation flag is cleared. |
| Any to deleted | `DELETE /nodes/{nodeId}` removes the definition and all versions. |

## Interfaces

| Route group | Routes |
|---|---|
| Definitions | `GET /nodes`, `POST /nodes`, `GET /nodes/{nodeId}`, `PATCH /nodes/{nodeId}`, `DELETE /nodes/{nodeId}` |
| Versions | `GET /nodes/{nodeId}/versions`, `POST /nodes/{nodeId}/versions`, `GET /nodes/{nodeId}/versions/{version}` |
| Validation | `POST /nodes/{nodeId}/validate` |
| Updates | `POST /nodes/check-updates`, `POST /nodes/update-availability` |
| Pickers | `GET /nodes/field-options` |

The full reference is [API](api.md). The events of this topic are `NodeCreated`, `NodeUpdated` and
`NodeDeleted`; see [events](events.md). The catalog is stored in the `nodes` table; see the data
model in the [overview](overview.md#data-model).

## Errors

| Code | Status | Condition |
|---|---|---|
| `NODE_001_NOT_FOUND` | 404 | The node, or the latest version its pointer names, does not exist. |
| `NODE_002_VERSION_NOT_FOUND` | 404 | The requested version does not exist. Presets and validation also return it. |
| `NODE_005_INVALID_CATEGORY` | 400 | The `category` filter is not a known category. |
| `NODE_006_INVALID_OPTIONS_SOURCE` | 400 | The `source` of `GET /nodes/field-options` is not supported. |
| `NODE_007_ALREADY_EXISTS` | 409 | `POST /nodes` names an existing `nodeId`. |
| `NODE_008_VERSION_EXISTS` | 409 | `POST /nodes/{nodeId}/versions` names an existing version. |
| `NODE_009_ADMIN_REQUIRED` | 403 | A catalog write by a caller without `platform.nodes:manage`. |
| `NODE_010_IN_USE` | 409 | `DELETE` without `force` while deployed pipelines use the node. |
| `NODE_011_USAGE_CHECK_UNAVAILABLE` | 503 | `DELETE` without `force` when the usage count cannot be determined. |

A request body that fails validation returns a `400` validation error from the shared handlers.

## Limits

| Limit | Value |
|---|---|
| `maxRetries` of a version | 0 to 5 |
| Layers a node version may declare | 2 |
| Page size of `GET /nodes` | 50 by default, at most 100 |
| Dynamic output handles | At most 20 |
| Picker call timeout | 10 seconds |
| Pages read for teams, users and queues | 10 pages of 100 |

## Related

- [Presets](presets.md)
- [Blocks](blocks.md)
- [Seeding](seeding.md)
- [Events](events.md)
- [Node middleware](../../concepts/node-middleware.md)
- [Pipelines](../pipelines/overview.md)
