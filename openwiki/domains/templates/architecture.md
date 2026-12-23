---
type: Domain Reference
title: Templates architecture
description: The components of the Templates service, what triggers each worker, the stores it uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:TemplatesServiceStack
- domain-layer:domain-templates
sources:
- id: templates-stack
  title: infra/stacks/templates_service_stack.py
  resource: ../../../infra/stacks/templates_service_stack.py
- id: templates-constants
  title: infra/constants/_services/templates.py
  resource: ../../../infra/constants/_services/templates.py
- id: templates-api-handler
  title: backend/src/templates/api/handler.py
  resource: ../../../backend/src/templates/api/handler.py
- id: templates-workers
  title: backend/src/templates/workers
  resource: ../../../backend/src/templates/workers
- id: hydration-stack
  title: infra/stacks/pipeline_hydration_stack.py
  resource: ../../../infra/stacks/pipeline_hydration_stack.py
provenance:
  extracted:
  - '46 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '4 event class(es) defined in domain/events.py; 2 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class, private_publish_helper, publish_event(variable).'
  - 'CDK detail_type patterns in the service stack: TenantDeletionRequested.'
  - 'DynamoDB table_name values declared in the service stack: TemplatesService.TEMPLATES_TABLE, TemplatesService.TEMPLATE_IMPORTS_TABLE.'
  - '6 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Templates service.
---

# Templates architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway and authorizer]
    gw --> api[Templates API function]
    api --> table[(templates table)]
    api --> jobs[(template-imports table)]
    api --> s3[(Artifact store)]
    api --> os[(ml-templates index)]
    api -- start --> imp{{Import state machine}}
    api -- start --> rb{{Rollback state machine}}
    imp --> itask[Import task function]
    rb --> rtask[Rollback task function]
    itask --> jobs
    rtask --> jobs
    itask --> gw
    rtask --> gw
    table -- stream --> proj[OpenSearch projector]
    proj --> os
    bus{{Event bus}} --> lin[Lineage events worker]
    bus --> dep[Deprovision worker]
    lin --> jobs
    dep --> jobs
    pub[Publisher worker] --> table
```

The diagram shows the API function, the two state machines and their task functions, the stores, and the
workers that react to the table stream and to events. The import and rollback tasks reach the destination
services through API Gateway, signed as the Templates service.

`TemplatesServiceStack` owns the `/templates` API resource, both tables and every function listed below.
The API function (`backend/src/templates/api/`) serves every route under `/templates` and the health route.
The state machines are created with deterministic names, and the API function receives their ARNs as
constructed strings rather than as references, because the functions share one imported execution role and a
real reference would create a dependency cycle in the CloudFormation template.

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `publisher` | Direct or asynchronous invocation | Runs the shared publish pipeline for a `publish_package` or `publish_resource` event. The IAM publish routes and the seeder call the same pipeline in process. |
| `opensearch_projector` | `templates` table stream, batches of 25, 3 retries, batch bisect on error, partial batch failures reported, failed batches to a dead-letter queue | Projects root records into the `ml-templates` index. Releases, references, edges, drafts and versions are ignored. A soft-deleted internal template is removed from the index. An `{"action": "reproject"}` invocation drops the index and rebuilds every document from the `templates` table. Browse is degraded until it ends, so run it while catalog writes are idle. |
| `import_task` | Import state machine task | Actions `plan`, `park`, `park_expired`, `create`, `activate` and `finalize`. It runs in the VPC and calls destination services through the shared API with `execute-api:Invoke`. It holds no direct invoke permission on a destination function. |
| `rollback_task` | Rollback state machine task | Actions `plan`, `delete` and `finalize`. It is a separate function from the import task, so one function never both creates and deletes. |
| `lineage_events` | One EventBridge rule per source, targeting the function directly, 2 retry attempts, dead-letter queue | Records whether imported resources still exist. |
| `deprovision_tenant` | EventBridge rule on `media-lake.tenants` `TenantDeletionRequested`, 2 retry attempts, dead-letter queue | Erases the tenant's partition of the `template-imports` table and acknowledges with `TenantDataErased`. |

The lineage and deprovision dead-letter queues retain messages for 14 days and have depth alarms.

## State machines

| Machine | Flow | Timeout |
|---|---|---|
| Import | `plan`, then reactivation `activate` for a reactivate run, otherwise a park for bindings or conflicts when the plan parks, then creation levels one at a time, activation of everything created, `finalize` | 30 days |
| Rollback | `plan`, deletion levels one at a time in reverse order, `finalize` | 1 day |

Both are standard state machines with X-Ray tracing and a log group with one month of retention. Their logs
exclude execution data, because state input and output can carry variable values. The details are in
[imports](imports.md).

## Stores

| Store | Use |
|---|---|
| `templates` table | The catalog. `PK = TENANT#{id}`, one global secondary index `GSI4` for availability by region, a stream with new and old images. |
| `template-imports` table | Jobs, installations, installed resources, lineage and the concurrency counter. No global secondary index and no stream. Time to live on the `ttl` attribute, stamped only when a job reaches a terminal state. |
| Artifact bucket, prefix `templates/` | Immutable manifests, bodies and checksums. The API and publisher functions read and write the prefix. The import task reads it only. |
| `ml-templates` index | The browse read model, one index with a `doc_type` discriminator of `package`, `resource` or `internal_template`. |

The stack publishes the names and ARNs of the tables, the artifact bucket name, and the ARNs of the API and
publisher functions as SSM parameters.

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (46 routes, verified from decorators)

- **GET** (21): `/templates`, `/templates/<template_id>/versions`, `/templates/<template_id>/versions/<version>`, `/templates/availability`, `/templates/catalog`, `/templates/categories`, `/templates/imports`, `/templates/imports/<job_id>`, `/templates/imports/<job_id>/mappings`, `/templates/installations`, `/templates/installations/<plane>/<entry_id>`, `/templates/installed-resources/<kind>/<resource_ref>`, `/templates/lineage/<destination>/<runtime_resource_id>`, `/templates/packages`, `/templates/packages/<package_id>`, `/templates/packages/<package_id>/dependencies`, `/templates/packages/<package_id>/releases/<version>`, `/templates/resources`, `/templates/resources/<resource_id>`, `/templates/resources/<resource_id>/releases/<version>`, `/templates/resources/<resource_id>/releases/<version>/body`
- **POST** (20): `/templates`, `/templates/<template_id>/versions`, `/templates/<template_id>/versions/<version>/import`, `/templates/<template_id>/versions/<version>/preview`, `/templates/hydrate`, `/templates/imports/<job_id>/bindings`, `/templates/imports/<job_id>/cancel`, `/templates/imports/<job_id>/conflicts`, `/templates/imports/<job_id>/reactivate`, `/templates/imports/<job_id>/retry`, `/templates/imports/<job_id>/rollback`, `/templates/installations/<plane>/<entry_id>/upgrade`, `/templates/installations/<plane>/<entry_id>/upgrade/preview`, `/templates/packages/<package_id>/releases/<version>/import`, `/templates/packages/<package_id>/releases/<version>/preview`, `/templates/packages/publish`, `/templates/resources/<resource_id>/releases/<version>/import`, `/templates/resources/<resource_id>/releases/<version>/preview`, `/templates/resources/publish`, `/templates/update-availability`
- **PUT** (3): `/templates/<template_id>`, `/templates/packages/<package_id>/availability`, `/templates/resources/<resource_id>/availability`
- **DELETE** (2): `/templates/<template_id>`, `/templates/installations/<plane>/<entry_id>`

## Events

Defined in `domain/events.py` (4): `PackagePublished`, `StandaloneResourcePublished`, `TemplatePublished`, `TenantDataErased`.

Confirmed emitted via direct `publish_event(Class(...))` (2): `PackagePublished`, `StandaloneResourcePublished`.

> Emission also uses indirection (private_publish_helper, publish_event(variable)), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `agent-deleted`, `prompt-archived`, `prompt-restored`, `skill-deleted`. Corroborate with the domain CDK rule before treating as live.

## CDK EventBridge detail-type patterns

`TenantDeletionRequested`

Literal/symbolic patterns from the service stack; symbolic constants are not rewritten as guessed wire values.

## Worker directories with handler.py (6)

`deprovision_tenant`, `import_task`, `lineage_events`, `opensearch_projector`, `publisher`, `rollback_task`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (32)

`availability`, `bindings`, `body_render`, `catalog_query`, `compat`, `dependency_graph`, `errors`, `events`, `facets`, `import_job`, `import_plan`, `import_state`, `installations`, `lineage`, `logical_id_stability`, `manifests`, `model_requirements`, `model_wait`, `models`, `partitions`, `permissions`, `reconcile`, `resolution`, `resource_refs`, `rollback`, `security_scan`, `semver`, `sharing`, `substitution`, `update_availability`, `update_plan`, `validation`

## DynamoDB tables (declared in service stack)

`TemplatesService.TEMPLATES_TABLE`, `TemplatesService.TEMPLATE_IMPORTS_TABLE`

## shared_utilities imports (AST)

`(root)`, `dynamo_utils`, `events`, `exceptions`, `health_route`, `id_utils`, `models`, `release`, `request_context`, `reserved_tenants`, `runtime_registry`, `service_signing`, `service_urls`, `system_identity`, `update_availability`
<!-- generated:facts:end -->
