---
type: Domain Overview
id: domain-nodes
title: Nodes
description: The Nodes service is the catalog of pipeline nodes, their versions, presets and
  blocks, and the service that validates node configuration and reports available updates.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-nodes
sources:
- id: backend-src-nodes
  title: backend/src/nodes
  resource: ../../../backend/src/nodes
- id: nodes-stack
  title: infra/stacks/nodes_service_stack.py
  resource: ../../../infra/stacks/nodes_service_stack.py
- id: nodes-construct
  title: infra/constructs/domain/nodes_service.py
  resource: ../../../infra/constructs/domain/nodes_service.py
- id: nodes-constants
  title: infra/constants/_services/nodes.py
  resource: ../../../infra/constants/_services/nodes.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: domain-nodes-layer
  title: layers/domain-nodes
  resource: ../../../layers/domain-nodes
- id: deploy-config-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
---

# Nodes

## Purpose

The Nodes service is the registry of the building blocks that pipelines are made from. It stores
each node definition and every released version of it, with the handles, parameters and
configuration schema the pipeline canvas and the pipeline compiler read. It also stores the
presets that give a node a saved configuration, and the blocks that save a connected group of
nodes. The service validates a node configuration against a version's schema and tells a caller
when a pinned node version has a newer release.

## Responsibilities

The service owns:

- node definitions, the latest-version pointer of each node, and node versions;
- the configuration schema of each version, generated from its declared parameters;
- node deprecation and the retirement of versions that call an API the platform does not serve;
- presets of three origins (`system`, `platform`, `tenant`), their versions and their search index;
- blocks (saved subgraphs) of two origins (`system`, `tenant`);
- the picker options that node forms request through `GET /nodes/field-options`;
- update-availability answers for node references;
- the catalog seeder, which loads node, preset and block content from the repository into the
  service's stores on every deploy.

It does not own:

| Concern | Owner |
|---|---|
| Building node artifacts and publishing their locations | The node build pipeline, which writes the artifact parameters the seeder reads |
| Running a node: middleware, references, errors, lineage | [Node middleware](../../concepts/node-middleware.md) |
| Pipelines that pin node versions, validate them and adopt patches | [Pipelines](../pipelines/overview.md) |
| Templates that bundle pipelines and the nodes they use | [Templates](../templates/overview.md) |
| Permission definitions and the authorizer | [Auth](../auth/overview.md) |
| The data that pickers list: connectors, teams, users, review queues, state-machine targets | [Connectors](../connectors/overview.md), [Teams](../teams/overview.md), [Users](../users/overview.md), [Reviews](../reviews/overview.md) and [Integrations](../integrations/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Node | A unit of pipeline work identified by a `nodeId` that matches `^[a-z][a-z0-9-]*[a-z0-9]$`. |
| Node definition | The summary record of a node: title, category, tags, deprecation state and the latest version. |
| Node version | One released, immutable definition of a node, identified by a `MAJOR.MINOR.PATCH` version. |
| Category | The intent of a node: `trigger`, `media_processing`, `content_analysis`, `content_generation`, `data_transformation`, `review`, `entities`, `asset_operations`, `collections`, `third_party_integration` or `flow`. |
| Execution pattern | How a node runs: `lambda`, `ecs_fargate`, `aws_batch`, `agentcore`, `human_approval`, `task_token` or `eventbridge`. |
| Parameter | The single declaration of one configuration value. The configuration schema, the form and the defaults derive from the parameters. |
| Handle | An input or output port. A handle carries one or more kinds and an optional named shape. |
| Preset | A named, validated configuration for one node, bound to node versions by a version range. |
| Origin | Who authored a preset or block: `system` (shipped with the product), `platform` (published by a platform administrator) or `tenant` (saved by a tenant). Blocks have no `platform` origin. |
| Tombstone | The record a soft delete leaves behind, flagged `deleted`, so that references to it still resolve. |
| Block | A named subgraph of at least two nodes, with the edges between them and the inputs and outputs it leaves open. |
| Retired version | A node version that the platform marks deprecated and replaces with a newer version of the same major. |
| Seeder | The CloudFormation custom resource that writes the shipped catalog into the service's stores. |

## Architecture

```mermaid
flowchart LR
    ui[Pipeline canvas and settings pages] --> gw[API Gateway]
    pipes[Pipelines service] --> gw
    gw --> api[Nodes API function]
    api --> table[(nodes table)]
    api --> osn[(nodes index)]
    api --> osp[(nodes-presets index)]
    api --> peers[Connectors, Teams, Users, Reviews, Integrations APIs]
    api --> bus{{Event bus}}
    table -- stream --> idx[Preset search indexer]
    idx --> osp
    idx -. failed records .-> dlq[[Indexer dead-letter queue]]
    s3[(Nodes content bucket)] --> seeder[Catalog seeder]
    seeder --> table
    seeder --> osn
    seeder --> bus
    bus --> pipes
    bus --> tmpl[Templates service]
```

The diagram shows the API function that serves `/nodes`, the table and two search indexes it
reads, the stream that projects presets into the preset index, the seeder that fills the catalog,
and the events that other services consume. See [architecture](architecture.md).

One Lambda function serves every route. The seeder runs as a custom resource when the stack
deploys, and the preset indexer runs on the table's stream.

## Data model

All records of the service live in one DynamoDB table, the `nodes` table. Node definitions, node
versions, presets and blocks are distinguished by the prefix of the sort key. Records of the
shipped catalog and of the platform live in the shared partition `SYSTEM#NODES`. A tenant's own
presets and blocks live in the partition `TENANT#{tenantId}#NODES`. The service stores no tenant
data in the shared partition.

```mermaid
erDiagram
    NODE_DEFINITION ||--|{ NODE_VERSION : "latest_version points to one of"
    NODE_DEFINITION ||--o{ PRESET : "is configured by"
    PRESET ||--o{ PRESET_VERSION : "publishes (system and platform)"
    BLOCK }o--|{ NODE_VERSION : "members pin exact versions"
    NODE_DEFINITION {
        string partition_key PK "SYSTEM#NODES"
        string sort_key "NODE#{nodeId}"
        string category
        string latest_version
        boolean deprecated
    }
    NODE_VERSION {
        string partition_key PK "SYSTEM#NODES"
        string sort_key "NODE#{nodeId}#VERSION#{semver}"
        json parameters
        json config_schema
        json connections
        string replaced_by
    }
    PRESET {
        string partition_key PK "SYSTEM#NODES or TENANT#{tenantId}#NODES"
        string sort_key "PRESET#{nodeId}#{presetId}"
        string origin
        string node_version_range
        number revision
        boolean deleted
    }
    PRESET_VERSION {
        string partition_key PK "SYSTEM#NODES"
        string sort_key "PRESET#{nodeId}#{presetId}#VERSION#{semver}"
        json configuration
    }
    BLOCK {
        string partition_key PK "SYSTEM#NODES or TENANT#{tenantId}#NODES"
        string sort_key "BLOCK#{blockId}"
        string origin
        number revision
        boolean deleted
    }
```

The diagram shows the four record families of the `nodes` table, their keys and the references
between them. A block names node versions by value, and a preset names a node by `node_id`; neither
is a table-level foreign key.

| Store | Contents |
|---|---|
| `nodes` table | The records above. Streams are on, with new and old images. |
| `nodes` OpenSearch index | One document per node definition, keyed by `node_id`, for `GET /nodes`. |
| `nodes-presets` OpenSearch index | One document per preset pointer row, keyed by the partition and sort key, for `GET /nodes/presets`. A preset's `configuration` is stored but not indexed. |
| `artifacts` bucket, `nodes-content/` prefix | The shipped catalog (`extensions/nodes/` under `nodes-content/nodes/`, `extensions/blocks/` under `nodes-content/blocks/`), read by the seeder. |

Retention and deletion:

- Node version content and preset versions are never rewritten after publication. Blocks are
  rewritten: a tenant update replaces the record and raises its revision, and the seeder overwrites
  each system block on every run. A node version
  row changes only through the governance fields `deprecated`, `deprecation_message` and
  `replaced_by`, and through the refresh of manifest-derived mirrors described in
  [seeding](seeding.md).
- `DELETE /nodes/{nodeId}` removes the definition and every version of the node. It does not remove
  the node's presets or blocks.
- Deleting a tenant preset or tenant block writes a tombstone. No time-to-live removes it.
- The table has point-in-time recovery. Deletion protection is on when the environment is
  `prod` or `production`.

Other services read the catalog through the API. The Pipelines service reads node versions to
validate and compile pipelines; see [catalog](catalog.md#interfaces).

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/nodes` | [API](api.md) |
| Events | [Events](events.md) |
| Catalog behaviour | [Catalog](catalog.md) |
| Preset behaviour | [Presets](presets.md) |
| Block behaviour | [Blocks](blocks.md) |
| Catalog loading | [Seeding](seeding.md) |
| Error codes | The error tables of each topic page |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

Every route requires a permission of the `nodes` family at the edge:

| Permission | Routes |
|---|---|
| `nodes:read` | Every read, `POST /nodes/{nodeId}/validate`, `POST /nodes/check-updates` and `POST /nodes/update-availability`. |
| `nodes:update` | Creating a node or a node version, `PATCH /nodes/{nodeId}`, and every preset and block write, including preset deletion and restore. |
| `nodes:delete` | `DELETE /nodes/{nodeId}`. |

The handler adds a second check for writes to the shared plane. Creating, updating, versioning
and deleting a node require `platform.nodes:manage`. Publishing a platform preset and changing
the governance fields of a system or platform preset require one of `platform.nodes:manage`,
`platform.nodes:*` or `platform:*`. A tenant holding `*:*` does not satisfy a `platform.*`
permission.

The health route `GET` `/nodes/health` requires `platform.observability:read`. It probes the nodes
table.

## Configuration

The service has no block in the deployment configuration. Its settings are environment variables
and constants in the stack.

| Setting | Applies to | Value |
|---|---|---|
| `NODES_TABLE_NAME` | API, indexer, seeder | The name of the `nodes` table. |
| `OPENSEARCH_ENDPOINT`, `OPENSEARCH_REGION` | API, indexer, seeder | The search domain. |
| `PLATFORM_API_BASE_URL` | API | The shared REST API URL (stage `v1`), used for the picker calls. When unset, every picker returns an empty list. |
| `PIPELINES_TABLE_NAME` | API | The pipelines table, scanned by the in-use check on node deletion. The nodes stack does not set it. When it is unset the check raises, and `DELETE /nodes/{nodeId}` without `force` answers 503. |
| `EVENT_BUS_NAME` | API, seeder | The event bus, injected by the function factory. When unset, `publish_event` publishes nothing. |
| `NODES_CONTENT_BUCKET`, `NODES_CONTENT_PREFIX`, `BLOCKS_CONTENT_PREFIX` | Seeder | The bucket and prefixes of the shipped catalog. The prefixes default to `nodes-content/nodes/` and `nodes-content/blocks/`. |
| `ENVIRONMENT`, `RESOURCE_PREFIX` | Seeder | Build the names of the SSM parameters the seeder reads. |
| Custom resource `Version` | Seeder | A manual re-run switch; see [seeding](seeding.md#when-the-seeder-runs). |

## Dependencies

| Calls | For |
|---|---|
| DynamoDB | The `nodes` table, and a scan of the pipelines table for the in-use check. |
| OpenSearch | The `nodes` and `nodes-presets` indexes. |
| EventBridge | Publishing events. |
| S3 | The seeder reads the `nodes-content/` prefix of the `artifacts` bucket. |
| Systems Manager | The seeder reads artifact keys, image URIs, artifact digests and the node-attachable layer allowlist. |
| Connectors, Teams, Users, Reviews and Integrations APIs | Picker options, through signed service-to-service reads. |

| Called by | For |
|---|---|
| The web application | The node palette, node forms, presets, blocks and settings pages, and `POST /nodes/check-updates`. |
| [Pipelines](../pipelines/overview.md) | Reading versions and schemas to validate, compile and deploy pipelines. |
| [Templates](../templates/overview.md) | Consuming `NodeDeleted` to track whether a template's nodes still exist. |

## Security and tenancy

- Node definitions, node versions, system and platform presets, and system blocks are shared by
  every tenant and are readable by every caller with `nodes:read`.
- Tenant presets and tenant blocks are stored in the caller's own partition. The partition key is
  derived from the caller's tenant on every read and write, so a read of another tenant's preset
  cannot be formed.
- The preset search applies a mandatory visibility filter: the caller's own presets or presets of
  origin `system` or `platform`. A request parameter can narrow the filter and cannot widen it. A
  caller without a tenant sees only shared presets.
- Writes to the shared plane need a `platform.nodes` permission in addition to the route's edge
  permission.
- The picker calls are signed with the function's own role, identify the service as `nodes-api`,
  and forward the caller's tenant. They read only; the role is granted `execute-api:Invoke` on four
  read routes. A caller needs only `nodes:read` to see a picker.
- The function runs in the platform VPC and uses an OpenSearch role scoped to the `nodes` and
  `nodes-*` indexes.
- The table uses AWS-managed encryption. The `artifacts` bucket blocks public access, requires TLS and
  uses S3-managed encryption, and is versioned.

## Limits

| Limit | Value | Reference |
|---|---|---|
| Page size of `GET /nodes` | 50 by default, at most 100 | [Catalog](catalog.md) |
| Page size of `GET /nodes/presets` | 50 by default, 1 to 100 | [Presets](presets.md) |
| `maxRetries` of a node version | 0 to 5 | [Catalog](catalog.md) |
| Layers a node may declare | 2 | [Seeding](seeding.md) |
| Members of a block | 2 to 40 | [Blocks](blocks.md) |
| Preset name, description, tags | 100 characters, 2,000 characters, 20 tags | [Presets](presets.md) |
| Time limit of the API function | 35 seconds | |
| Time limit of the seeder | 15 minutes | [Seeding](seeding.md) |

## Operations

- The preset indexer reads the table stream in batches of 25 records with 3 retries, splits a
  failing batch, and reports failures per record. A record that exhausts its retries goes to the
  indexer's dead-letter queue, which has a depth alarm and an escalator when the alarm topic is
  configured.
- A missing artifact, an invalid preset or an invalid block fails the deploy. Each category is
  reported in its own error, and the first category with failures stops the run. A manifest that
  fails validation is counted in `errors` and does not fail the deploy.
- The preset index is rebuilt by invoking the indexer with `{"action": "reindex"}`; see
  [presets](presets.md#search-and-the-library).
- The post-deploy health route `GET` `/nodes/health` reports whether the nodes table is
  reachable.

## Related

- [Catalog](catalog.md)
- [Presets](presets.md)
- [Blocks](blocks.md)
- [Seeding](seeding.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Domain layering](../../concepts/domain-layering.md)
- [API runtime](../../concepts/api-runtime.md)
- [Node middleware](../../concepts/node-middleware.md)
- [Tenancy](../../concepts/tenancy.md)
- [Pipelines](../pipelines/overview.md)
- [Templates](../templates/overview.md)
