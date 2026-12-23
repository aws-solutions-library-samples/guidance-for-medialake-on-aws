---
type: Domain Overview
id: domain-templates
title: Templates
description: The Templates service holds the catalog of shipped and authored templates and installs them into tenants through the owning services.
status: draft
owners:
- media-platform
resource_refs:
- stack:TemplatesServiceStack
- domain-layer:domain-templates
sources:
- id: backend-src-templates
  title: backend/src/templates
  resource: ../../../backend/src/templates
- id: templates-stack
  title: infra/stacks/templates_service_stack.py
  resource: ../../../infra/stacks/templates_service_stack.py
- id: templates-constants
  title: infra/constants/_services/templates.py
  resource: ../../../infra/constants/_services/templates.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: deploy-config-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
---

# Templates

## Purpose

The Templates service is the catalog of reusable content for Media Lake and the engine that
installs it. A template is a pipeline, node, agent, prompt, schema, skill or entity view,
published as an immutable, versioned release. A package groups several such resources with the
dependencies between them. The service lists what a tenant may install, checks that the
deployment can host it, creates the resources in the services that own them, and records where
every installed resource came from.

## Responsibilities

The service owns:

- the catalog of packages and standalone resources shipped with the product, and the catalog of
  internal templates that tenants and platform administrators author;
- immutable publication: validation, secret scanning, checksums and release records;
- per-tenant availability of catalog entries and the environment gates that decide whether an
  entry can be installed in a deployment;
- import jobs: planning, variables, integration bindings, creation, activation, retry, cancel,
  reactivation and rollback;
- installations: one tenant's standing installation of one catalog entry, and the shared
  installed-resource records that let several installations use one copy of a resource;
- upgrade and uninstall, including the three-way reconciliation against the tenant's edits;
- lineage: from an installed resource back to the entry and version it came from;
- deploy-time hydration of shipped content into tenants;
- version update-availability for the resources that other services list.

It does not own:

| Concern | Owner |
|---|---|
| The resources an import creates, and their validation | The destination service: [Pipelines](../pipelines/overview.md), [Nodes](../nodes/overview.md), [Agents](../agents/overview.md), [Prompts](../prompts/overview.md), [Schema](../schema/overview.md), [Entities](../entities/overview.md) |
| Integration credentials | [Integrations](../integrations/overview.md) |
| Tenant lifecycle | [Tenants](../tenants/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Plane | Which kind of catalog entry: `package`, `resource` (a standalone resource) or `internal_template`. |
| Package | A release-versioned group of resources with a dependency graph. Installed whole. |
| Standalone resource | One resource of one kind with its own releases. |
| Internal template | A template that a tenant or platform administrator authors in the service: a mutable draft and immutable SemVer versions. |
| Release | One immutable published version of a package or standalone resource. |
| Resource kind | `pipeline`, `node`, `agent`, `prompt`, `schema`, `skill` or `entity-view`. |
| Destination | The service that creates a kind: `pipelines`, `nodes`, `agents`, `prompts`, `schemas`, `skills` or `entity-views`. |
| Logical id | The name a package gives a resource. It is the join key between releases and between a body's `{{ref:<logical id>}}` references. |
| Variable | A value an installer supplies, substituted into a body as `${name}`. |
| Binding | A choice of integration for a node's integration requirement. |
| Import job | The durable record of one install, upgrade or uninstall run. |
| Installation | One tenant's standing install of one entry. |
| Installed resource | The tenant's one copy of a catalog resource, with every installation that consumes it. |
| Lineage | The record that ties a runtime resource to the catalog entry and version it came from. |
| Hydration | Deploy-time installation of shipped content into a tenant as the installer actor. |
| Partition | The owner of catalog content: `SYSTEM` (shipped), `PLATFORM` (deployment authored) or a tenant id. |

## Architecture

```mermaid
flowchart LR
    users[Users and services] --> api[Templates API]
    seeder[Deploy seeder and CI] -- publish, hydrate --> api
    api --> catalog[(templates table)]
    api --> s3[(Artifact store, S3)]
    api --> os[(ml-templates index)]
    api --> imports[(template-imports table)]
    api --> sfn{{Import and rollback state machines}}
    sfn --> tasks[Import and rollback task workers]
    tasks --> imports
    tasks --> dest[Destination services through API Gateway]
    bus{{Event bus}} --> lineage[Lineage events worker]
    bus --> erase[Deprovision worker]
    lineage --> imports
    erase --> imports
    catalog -- stream --> proj[OpenSearch projector]
    proj --> os
```

The diagram shows the API, the two tables and the artifact store, the state machines that run
installs, and the workers that react to events. See [architecture](architecture.md).

The Templates API is one Lambda function for every route under `/templates`. Imports are
driven by two AWS Step Functions state machines, not by queues. Every resource an import creates
is created through the owning service's public route, signed as the Templates service, and the
destination re-authorizes the acting user. See [imports](imports.md).

## Data model

The service keeps two tables. The `templates` table holds the catalog: roots, releases,
resolved resource references, dependency edges and internal template drafts and versions. The
`template-imports` table holds per-tenant operational state: import jobs, installations,
installed resources, lineage and a concurrency counter. Immutable bodies and manifests are in the
shared artifact bucket under `templates/`.

```mermaid
erDiagram
    PACKAGE ||--o{ PACKAGE_RELEASE : has
    PACKAGE_RELEASE ||--o{ RESOURCE_REF : resolves
    PACKAGE_RELEASE ||--o{ DEPENDENCY_EDGE : orders
    STANDALONE_RESOURCE ||--o{ RESOURCE_RELEASE : has
    INTERNAL_TEMPLATE ||--o| DRAFT : edits
    INTERNAL_TEMPLATE ||--o{ TEMPLATE_VERSION : freezes
    INSTALLATION }o--o{ INSTALLED_RESOURCE : consumes
    IMPORT_JOB }o--|| INSTALLATION : operates_on
    INSTALLED_RESOURCE ||--o| LINEAGE : recorded_as
```

The diagram shows the catalog records on the left and the per-tenant records on the right. See
[catalog](catalog.md) and [installations](installations.md) for the keys and fields.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/templates` | [API](api.md) |
| Browse, detail and availability | [Catalog](catalog.md) |
| Publish and internal template authoring | [Publishing](publishing.md) |
| Previews, import jobs and recovery | [Imports](imports.md) |
| Installations, upgrade, uninstall and lineage | [Installations](installations.md) |
| Hydration and the shipped library | [Hydration](hydration.md) |
| Events | [Events](events.md) |
| Error codes | The `TEMPLATE-…` codes in the topic pages; the code definitions are in `backend/src/templates/domain/errors.py` |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

The nine permissions are `templates:list`, `templates:read`, `templates:import`,
`templates:create`, `templates:update`, `templates:delete`, `templates:publish`,
`templates:deprecate` and `templates:admin`. `templates:publish` and `templates:deprecate` are
service-principal capabilities: the publish routes accept only an IAM caller, whatever
permissions a user token holds. The route table maps each route to a permission; see
[API](api.md).

## Configuration

| Setting | Value or source | Effect |
|---|---|---|
| `IMPORT_JOB_TTL_DAYS` | `90` | Days a terminal import job is kept. The `ttl` attribute is stamped only when a job reaches a terminal state. |
| `PLATFORM_CAPABILITIES` | The deployed domain layers, derived at synth | Capabilities the deployment declares to the availability gates. |
| `PLATFORM_VERSION` | The application platform version | Compared with an entry's `min_platform_version`. |
| `TEMPLATES_SEARCH_INDEX` | `ml-templates` | Name of the catalog read model index. |
| `HYDRATION_SWEEP_SCHEDULE_HOURS` | `6` | Interval of the hydration reconciliation sweep. |
| `reframe.enabled` | Deployment configuration | When `false`, the reframe default pipelines `social-reframe-pipeline`, `smart-crop-analyze-pipeline` and `batch-download-pipeline` are not hydrated. |

## Dependencies

| Calls | For |
|---|---|
| Pipelines, Nodes, Agents, Prompts, Schema and Entities APIs | Creating, activating, updating, observing and deleting resources, through API Gateway with a SigV4 signature. |
| Integrations API | Listing the actor's integrations for binding matches. |
| Models API | `POST /models/runtime/requirements`: what an import would do about each model it needs (preview and checks, as dry runs) and the request that installs the missing ones, on behalf of the importing user. |
| OpenSearch | The `ml-templates` browse index. |
| S3 | Immutable manifests and bodies. |
| Step Functions | The import and rollback executions. |
| EventBridge | Publishing events and consuming lifecycle events. |

| Called by | For |
|---|---|
| The web application and assistants | Browse, preview, import, upgrade, uninstall and job tracking. |
| The deploy seeder and CI | Publishing releases and hydrating shipped content. |
| Pipelines, Prompts and other services that list resources | `POST` `/templates/update-availability` and lineage reads. |
| The Entities service | Reading a shipped release body. |

## Security and tenancy

- Every item in both tables is keyed by `TENANT#{id}`. Shipped content is in `TENANT#SYSTEM`
  and is written only by the publish routes and the deploy seeder. Deployment-authored platform
  content is in `TENANT#PLATFORM` and needs `templates:admin`. A tenant's internal templates are
  in its own partition.
- A caller can write only its own partition, `PLATFORM` (with `templates:admin`) or, as a
  service, `SYSTEM`. A tenant administrator has no exception: no route writes another tenant's
  partition.
- An entry a tenant may not see answers as not found (`TEMPLATE-001`), so the response does not
  confirm the entry exists.
- A destination call carries the acting user's tenant, user and permissions inside the signed
  headers, so an import cannot create what the user could not create by hand.
- Variable values that look like credentials are refused (`TEMPLATE-004`). Credentials reach an
  import only through integration bindings.
- Governance actions write structured audit log records that drop `variables`, `body`,
  `secrets`, `credentials` and `token` fields.
- When a tenant is deleted, the deprovision worker erases the tenant's partition of the
  `template-imports` table. See [installations](installations.md).

## Limits

| Limit | Value | Reference |
|---|---|---|
| Resources in one package or one import with its dependencies | 100 | [Imports](imports.md) |
| Concurrent unsettled import jobs per tenant | 10 | [Imports](imports.md) |
| Catalog page size | 20 by default, 100 at most | [Catalog](catalog.md) |
| References in one `update-availability` call | 1 to 100 | [Catalog](catalog.md) |
| Search text | 256 characters | [Catalog](catalog.md) |
| Release notes of a publish | 60,000 characters | [Publishing](publishing.md) |
| Release notes of an internal version | 2,000 characters | [Publishing](publishing.md) |
| README of a publish | 200,000 characters | [Publishing](publishing.md) |
| Time a job waits for bindings or conflict answers | 7 days | [Imports](imports.md) |
| Import execution | 30 days | [Imports](imports.md) |
| Rollback execution | 1 day | [Imports](imports.md) |
| Concurrent resource tasks within one dependency level | 10 | [Imports](imports.md) |
| Lease of a shared resource | 31 days | [Installations](installations.md) |

## Operations

- Each of the lineage events worker and the deprovision worker has a dead-letter queue with a
  14-day retention and a depth alarm. The projector's stream mapping has its own dead-letter
  queue.
- The import and rollback state machines log all events to a log group with one month of
  retention, trace with X-Ray, and exclude execution data from the logs.
- The hydration reconciliation sweep runs every six hours and has a failure alarm.
- `GET` `/templates/health` needs `platform.observability:read` and checks the `templates` table.
- An `{"action": "reproject"}` invocation of the OpenSearch projector drops the `ml-templates` index and rebuilds
  every browse document from the `templates` table. Browse is degraded until it ends, so run it while catalog writes
  are idle.
  Availability changes also reproject the changed entry synchronously.

## Related

- [Catalog](catalog.md)
- [Publishing](publishing.md)
- [Imports](imports.md)
- [Installations](installations.md)
- [Hydration](hydration.md)
- [OMC Narrative Package](omc-narrative-package.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Domain layering](../../concepts/domain-layering.md)
- [API runtime](../../concepts/api-runtime.md)
