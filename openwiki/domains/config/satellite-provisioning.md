---
type: Domain Topic
title: Config satellite provisioning
description: How the satellite manager provisions, synchronizes and decommissions a satellite region, the IAM limits it runs under, and the satellite-side workers.
status: draft
owners:
- media-platform
sources:
- id: config-satellite-support
  title: infra/constructs/domain/satellite_support.py
  resource: ../../../infra/constructs/domain/satellite_support.py
- id: config-satellite-manager
  title: backend/src/config/workers/satellite_manager
  resource: ../../../backend/src/config/workers/satellite_manager
- id: config-provision
  title: backend/src/config/workers/satellite_manager/provision.py
  resource: ../../../backend/src/config/workers/satellite_manager/provision.py
- id: config-decommission
  title: backend/src/config/workers/satellite_manager/decommission.py
  resource: ../../../backend/src/config/workers/satellite_manager/decommission.py
- id: config-satellite-roles
  title: backend/src/config/workers/satellite_manager/satellite_roles.py
  resource: ../../../backend/src/config/workers/satellite_manager/satellite_roles.py
- id: config-role-boundary
  title: backend/src/config/workers/satellite_manager/role_boundary.json
  resource: ../../../backend/src/config/workers/satellite_manager/role_boundary.json
- id: config-layer-sync
  title: backend/src/config/workers/satellite_layer_sync/handler.py
  resource: ../../../backend/src/config/workers/satellite_layer_sync/handler.py
- id: config-artifact-sync
  title: backend/src/config/workers/satellite_artifact_sync/handler.py
  resource: ../../../backend/src/config/workers/satellite_artifact_sync/handler.py
- id: config-redrive
  title: backend/src/config/workers/satellite_redrive/handler.py
  resource: ../../../backend/src/config/workers/satellite_redrive/handler.py
- id: config-health-check
  title: backend/src/config/workers/satellite_health_check/handler.py
  resource: ../../../backend/src/config/workers/satellite_health_check/handler.py
- id: config-service-proxy
  title: backend/src/config/workers/service_proxy/handler.py
  resource: ../../../backend/src/config/workers/service_proxy/handler.py
- id: config-cf-template-generator
  title: backend/src/config/workers/cf_template_generator/handler.py
  resource: ../../../backend/src/config/workers/cf_template_generator/handler.py
---

# Config satellite provisioning

## Overview

The Config API starts the work on a satellite; the **satellite manager** does it. The manager is
one Lambda function, `satellite-manager`, invoked by the Step Functions state machine
`{prefix}-{env}-satellite-region-manager`. The state machine has one task that invokes the
manager, retries a `States.TaskFailed` error twice with an interval of 30 seconds and a backoff rate of 2,
fails on any error that remains, and times out after one hour.

The manager routes on the `action` field of its input.

| Action | Effect |
|---|---|
| `PROVISION` | Builds the regional foundation. |
| `DECOMMISSION` | Removes it. |
| `SYNC` | Converges the same-account redrive role and forwarding rule. |
| `MODEL_RUNTIME` | Deploys, updates or deletes a runtime-model location's foundation stack. The step is described in [Models](../models/overview.md). |

A missing `action` means `PROVISION`. Any other value raises an error.

## Rules and behaviour

### Provisioning

`PROVISION` runs the steps below in order. Each is safe to repeat. On success the record becomes `active` and
the manager publishes `SatelliteRegionProvisioned`. On any error the record becomes `failed`, the
manager publishes `SatelliteProvisioningFailed` with the failed step, and the execution fails.

| Step | Action |
|---|---|
| 1 | Assume the satellite's provisioning role (one hour) when the satellite has one; same-account satellites use the manager's own credentials. |
| 2 | Create two buckets, `{prefix}-{env}-connector-artifacts-{account}-{region}` and `{prefix}-{env}-pipeline-io-{account}-{region}`. Each gets default encryption with SSE-S3 and a full public access block; a failure to set the block stops provisioning. |
| 3 | Copy `latest.zip` of the `shared-utilities` layer from the primary artifact bucket and publish it as a Lambda layer for Python 3.13. A missing ZIP fails provisioning. |
| 4 | Create the event bus `{prefix}-{env}-satellite-bus-{account}-{region}`. |
| 5 | Create the forwarding dead-letter queue `…-satellite-fwd-dlq-…` with a 14-day retention, a 300-second visibility timeout and a queue policy that lets only the satellite's forwarding rule send to it. |
| 6 | Create the forwarding rule `…-satellite-fwd-…` and its target, the primary bus, with the queue as dead-letter target. |
| 7 | Create the redrive Lambda function `…-satellite-redrive-…` (Python 3.13, arm64, 256 MB, 300 seconds) with its role and the `shared-utilities` layer, from the inline handler described under Operations, then set `DLQ_QUEUE_URL` on it. |
| 8 | Copy every object under `connectors/` and `nodes/` from the primary artifact bucket to the satellite artifact bucket. A failed object is logged and skipped. |
| 9 | For a cross-account satellite, allow the account to put events on the primary bus. |
| 10 | Check that the artifact bucket, the bus and the redrive function exist. The result is logged and does not affect the status. |

The forwarding rule matches the detail types `ObjectIngested`, `ConnectorHealthCheck`,
`ConnectorHealthCheckFailed`, `PipelineExecutionStarted`, `PipelineExecutionCompleted`,
`PipelineExecutionFailed` and `AssetRestoreCompleted`. A same-account rule hands events to the CDK
role `{prefix}-{env}-satellite-event-forwarding`; a cross-account rule uses the customer's
`MediaLakeEventDeliveryRole`. The primary bus is the classic bus of the primary region.

A region's resources are named by account and region, not by tenant. A tenant's satellite and the
`PLATFORM` satellite for the same account and region share one foundation.

### Decommissioning

`DECOMMISSION` takes `force` and an optional `grace_period_seconds`, which defaults to 86,400.

1. The manager refuses the primary account and region, whatever `force` says.
2. It refuses a satellite that hosts a runtime-model location, and checks again just before it
   deletes anything.
3. Without `force` it refuses a satellite that has active connectors or pipelines.
4. Without `force`, with a positive grace period, it waits. The API route sets the status to
   `decommissioning` before it starts the execution and does not record a start time, so the
   manager treats the grace period as not yet elapsed and returns `waiting` without deleting.
   A decommission without `force` through the API therefore leaves the satellite in
   `decommissioning`. A `force` execution skips the wait.
5. When another live satellite uses the same account and region, the manager marks only this
   record `decommissioned`, keeps the regional foundation and publishes
   `SatelliteRegionDecommissioned`.
6. Otherwise it deletes, in order, the connector Lambdas, the pipeline Lambdas, the proxy Lambdas
   and transfer bucket of a cross-account satellite, the redrive function, the forwarding queue,
   the forwarding rule, the bus, the layers, the buckets (emptied first), and the account's
   statement on the primary bus policy. It then marks the record `decommissioned` and publishes
   `SatelliteRegionDecommissioned`.

The sweeps over Lambda function names never run when the target is the primary account and
region, because those names carry no account or region and would match the primary deployment.
Any other error marks the record `failed`. A runtime-model refusal returns the record to `active`.

### Sync

`SYNC` through the state machine handles a same-account satellite only. It re-applies the
boundary to the shared redrive role and, when the input names a region, re-puts the region's
forwarding rule and target, sets the redrive function's queue URL and the queue policy, and
re-registers the teardown rows. It returns `forwarding: absent` when the region has no bus or no
forwarding queue. It skips a cross-account satellite. The `syncType` of the route is not read.

Layers and artifacts have their own workers.

| Worker | Trigger | Behaviour |
|---|---|---|
| `satellite-layer-sync` | A successful CodeBuild build of a satellite-synced layer, through the default-bus rule `{prefix}-{env}-satellite-layer-sync-trigger`, with two retries. | For each active satellite of every tenant: copy the layer ZIP, publish a layer version, point every function whose name starts with `{prefix}-{env}-` and that uses the layer at the new version, and set `layer_sync_status`. A failure sets it to `failed` and publishes `SatelliteLayerSyncFailed`. |
| `satellite-artifact-sync` | None. | Copies `connectors/` and `nodes/` to each active satellite and sets `artifact_sync_status`. A failure publishes `SatelliteArtifactSyncFailed`. No rule, route or state machine step invokes it. |

The only synced layer is `shared-utilities`. A scan failure fails the invocation, so the retry and
dead-letter paths engage. One satellite's failure does not stop the others.

### Cross-account template

The `cf-template-generator` worker builds the onboarding template and returns it with the Media
Lake principal and a trust policy that requires the external ID. The template creates a
permissions boundary and three roles in the customer account: `MediaLakeTrustRole`, which the
manager assumes, `MediaLakeExecutionRole` and `MediaLakeEventDeliveryRole`. With the `models`
service enabled it also creates a deployer role for runtime-model foundations. The trust role
includes `lambda:GetFunctionConfiguration`, which the redrive queue update reads. Its
`STACK_VERSION` is `1.1.0`. The worker uploads the template to a bucket and signs a 7-day link
only when `TEMPLATE_BUCKET` is set, and no stack sets it.

## Interfaces

The manager role is shared by the manager, the layer sync worker and the artifact sync worker.

- **Permissions boundary.** The managed policy `{prefix}-{env}-satellite-role-boundary` is
  rendered from `role_boundary.json`. It caps the redrive role at its queue reads, publishing to
  the primary bus and its own logs. The manager may create the redrive role, set its boundary or
  write a policy on it only when the role carries that boundary. `satellite_roles.py` raises
  `SatelliteRoleBoundaryError` before any IAM call when `SATELLITE_ROLE_BOUNDARY_ARN` is unset or
  malformed. The manager has no permission to remove a boundary.
- **Primary deployment.** Explicit denies stop the role from reading, changing or invoking any
  function in the primary region, from changing event source mappings on primary-region
  functions, and from assuming any role in its own account.
- **Named resources.** Buses, forwarding rules, queues, alarms and log groups are granted by their
  satellite name patterns. `lambda:ListFunctions`, `events:PutPermission`,
  `events:RemovePermission`, `sts:*` and a `lambda:FunctionArn`-conditioned
  `lambda:CreateEventSourceMapping` stay on `*`.
- **Redrive role.** `{prefix}-{env}-satellite-redrive-role` is the only same-account role the
  manager creates. Every same-account satellite shares it, so decommissioning keeps it. The
  manager registers it, the redrive function, the queue and the rule for the teardown sweep under
  tenant `platform` and service `config`, and removes the entries of deleted resources.

## Limits

| Limit | Value |
|---|---|
| State machine timeout | 1 hour. |
| State machine task retries | 2, after 30 and 60 seconds. |
| Manager Lambda profile | 4,096 MB, 15 minutes. |
| Layer sync, artifact sync and template generator profile | 1,024 MB, 5 minutes. |
| Forwarding queue retention | 14 days. |
| Redrive function | 256 MB, 300 seconds. |
| Default decommission grace period | 86,400 seconds. |

## Operations

**Redrive function.** The function that provisioning deploys runs a short handler that the
manager writes into a ZIP at `handler.zip` under the `redrive` prefix; it does not run the `satellite_redrive`
worker code. The handler reads the forwarding queue in batches of ten until the queue is empty,
puts each message's `source`, `detail-type` and `detail` on the bus named by `TARGET_BUS_ARN`,
and deletes the message. It does not read the response's `FailedEntryCount`, so a message the bus
rejects is deleted. An exception leaves the message in the queue. Nothing creates a schedule or
trigger for the function, so the queue is drained only when someone invokes it.

**Redrive worker.** `workers/satellite_redrive` is not deployed by any stack or by the manager.
Its code replays a message with the stored event identifiers, treats a rejected entry as a
failure, defers a message by its receive count (30, 60, 120, 300 and 900 seconds) and discards it
after five attempts. It reads up to ten messages per poll and up to 50 polls per invocation.

**Health check worker.** `satellite_health_check` checks the artifact bucket, the bus and the
redrive function of the active and degraded satellites of one tenant, marks a satellite
`degraded` and publishes `SatelliteDegraded` when a check fails, and restores `active` when all
pass. It is deployed by no stack, so no job runs it.

**Service proxy.** `service_proxy` runs one AWS operation in a proxy region for the services
`textract`, `rekognition`, `comprehend`, `transcribe`, `translate`, `polly`, `mediaconvert` and
`bedrock`. It takes its payload inline or from an S3 object, and can write the result to an S3 object.
With a Step Functions task token it reports the result after the operation, retrying the callback
three times and treating an expired token as final. The 256 KB helper threshold in the module is
not applied by the handler. It is deployed by no stack.

**Unused modules.** `domain/proxy_resolver.py` (a four-tier route to an AWS service),
`infra/capability_registry.py` (a regional capability matrix), `domain/version_checker.py`,
`workers/satellite_manager/async_job_provisioner.py` and `observability.py` have no caller
outside tests. A test fails when the manager's handler, provisioning or decommissioning code
imports the last two.

## Related

- [Overview](overview.md)
- [Satellite regions](satellites.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [Satellite regions](../../concepts/satellite-regions.md)
