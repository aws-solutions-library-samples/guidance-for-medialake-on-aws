---
type: Domain Reference
title: Uploads architecture
description: The components of the Uploads service, what triggers each function, the stores it uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:UploadsServiceStack
sources:
- id: uploads-stack
  title: infra/stacks/uploads_service_stack.py
  resource: ../../../infra/stacks/uploads_service_stack.py
- id: uploads-api-handler
  title: backend/src/uploads/api/handler.py
  resource: ../../../backend/src/uploads/api/handler.py
- id: uploads-worker
  title: backend/src/uploads/workers/asset_registered/handler.py
  resource: ../../../backend/src/uploads/workers/asset_registered/handler.py
- id: uploads-seed
  title: infra/custom_resources/seed_managed_intake/handler.py
  resource: ../../../infra/custom_resources/seed_managed_intake/handler.py
- id: lambda-profiles
  title: infra/constructs/compute/lambda_profiles.py
  resource: ../../../infra/constructs/compute/lambda_profiles.py
provenance:
  extracted:
  - 'placeholder'
  inferred:
  - The components, triggers and stores of the Uploads service.
---

# Uploads architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> auth[Custom authorizer]
    gw --> api[Uploads API function]
    auth --> alias[(upload-aliases table)]
    api --> sess[(upload-sessions table)]
    api --> alias
    api --> s3[(S3 buckets)]
    api -- SigV4 --> assetsapi[Assets API]
    api -- SigV4 --> connapi[Connectors API]
    assetsapi --> bus{{Central event bus}}
    bus -- AssetCreated --> rule[Rule]
    rule --> q[[uploads-asset-registered]]
    q --> worker[asset_registered worker]
    q -. after 3 receives .-> dlq[[Dead-letter queue]]
    worker --> sess
    worker -- UploadRegistered --> bus
    seed[Seed custom resource] --> alias
```

The diagram shows the API function and its stores and callees, the path from the `AssetCreated`
event to the correlation worker, the dead-letter queue, and the seed that writes the intake alias.

`UploadsServiceStack` deploys the service. It imports the shared REST API and its authorizer from
SSM parameters, creates both tables, the API function, the worker, its queue and rule, and the seed
resource, and then triggers an API deployment so that `/uploads` goes live. The Uploads API function
(`backend/src/uploads/api/handler.py`, bundled from `backend/src/uploads`) serves every route under
`/uploads` with a single route table, and runs on the standard API Lambda profile.

The package has a flat layout. Route logic is in `api/handler.py`, with helpers in `contexts.py`,
`destination.py`, `connector_targets.py`, `aliases.py`, `grants.py`, `locations.py` and
`registration.py`, and S3, DynamoDB and validation helpers in `utils/`.

## Functions

| Function | Trigger | Purpose |
|---|---|---|
| Uploads API (`api.handler.handler`) | API Gateway, resource `/uploads` and its children | Presign, sign part, complete, abort, sessions, targets, aliases, grants, access and locations. |
| `asset_registered` (`workers.asset_registered.handler.handler`) | SQS queue `uploads-asset-registered`, batch size 10, partial batch responses | Link an upload session to its asset and publish `UploadRegistered`. |
| Seed custom resource | CloudFormation create and update | Write the protected `Media Lake intake` alias. |

The API function has an `execute-api:Invoke` grant on the Assets routes under `assets` and the
`GET` routes under `connectors`. The worker function uses the background Lambda profile, and
the queue's visibility timeout of 330 seconds exceeds the worker's timeout of 300 seconds.

## Stores

| Store | Contents |
|---|---|
| `upload-sessions` table | Upload sessions, with the `userId-createdAt-index` index and a time-to-live attribute `ttl`. |
| `upload-aliases` table | Aliases, grants, access rows and location memory, with the `resource-index` index. |
| Uploads bucket | Objects of the managed contexts, under `user/`, `shared/` and `scratch/`. Created in `DataPlaneStack`. |
| Connector buckets | Objects of connector and alias uploads, outside this service's stack. |

Record keys are listed in [overview](overview.md#data-model).

## Related

- [Overview](overview.md)
- [Sessions](sessions.md)
- [Targets](targets.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
<!-- generated:facts:end -->
