---
type: Domain Topic
title: Models runtime operations
description: Locations, placement policies, previews and rollouts, the workers and state machines
  of the runtime control plane, reconciliation, status delivery and alarms.
status: draft
owners:
- media-platform
sources:
- id: runtime-location-routes
  title: backend/src/models/runtime/api/routes/locations.py
  resource: ../../../backend/src/models/runtime/api/routes/locations.py
- id: runtime-placement
  title: backend/src/models/runtime/state/placement.py
  resource: ../../../backend/src/models/runtime/state/placement.py
- id: runtime-placement-rules
  title: backend/src/models/runtime/state/placement_rules.py
  resource: ../../../backend/src/models/runtime/state/placement_rules.py
- id: runtime-preview
  title: backend/src/models/runtime/state/preview.py
  resource: ../../../backend/src/models/runtime/state/preview.py
- id: runtime-estimates
  title: backend/src/models/runtime/state/estimates.py
  resource: ../../../backend/src/models/runtime/state/estimates.py
- id: runtime-rollout-waves
  title: backend/src/models/runtime/state/rollout_waves.py
  resource: ../../../backend/src/models/runtime/state/rollout_waves.py
- id: runtime-location-attach
  title: backend/src/models/runtime/state/location_attach.py
  resource: ../../../backend/src/models/runtime/state/location_attach.py
- id: runtime-location-trust
  title: backend/src/models/runtime/state/location_trust.py
  resource: ../../../backend/src/models/runtime/state/location_trust.py
- id: runtime-location-rules
  title: backend/src/models/runtime/state/location_rules.py
  resource: ../../../backend/src/models/runtime/state/location_rules.py
- id: runtime-status-envelope
  title: backend/src/models/runtime/state/status_envelope.py
  resource: ../../../backend/src/models/runtime/state/status_envelope.py
- id: runtime-deploy-model
  title: backend/src/models/runtime/workers/deploy_model
  resource: ../../../backend/src/models/runtime/workers/deploy_model
- id: runtime-locations-worker
  title: backend/src/models/runtime/workers/locations/flow.py
  resource: ../../../backend/src/models/runtime/workers/locations/flow.py
- id: runtime-status-verifier
  title: backend/src/models/runtime/workers/status_verifier
  resource: ../../../backend/src/models/runtime/workers/status_verifier
- id: runtime-build-finalizer
  title: backend/src/models/runtime/workers/build_finalizer
  resource: ../../../backend/src/models/runtime/workers/build_finalizer
- id: runtime-drivers-remote
  title: backend/src/models/runtime/drivers/remote.py
  resource: ../../../backend/src/models/runtime/drivers/remote.py
- id: model-runtime-stack
  title: infra/stacks/model_runtime_stack.py
  resource: ../../../infra/stacks/model_runtime_stack.py
- id: model-runtime-constants
  title: infra/constants/_services/model_runtime.py
  resource: ../../../infra/constants/_services/model_runtime.py
---

# Models runtime operations

## Overview

This page describes how the runtime control plane places deployments in locations, rolls out
changes, reconciles drift and reports health. The install and upgrade flow is on
[Runtime models](runtime-models.md).

## Rules and behaviour

### Locations

A location is a place where deployments run. `home` is the deployment's own account and Region. A
`satellite` location is a platform satellite account that the control plane has attached.

- **Home.** A custom resource writes the `LOCATION#home` item at deploy time with the residency
  labels from `models.runtime.home_location.residency`. Home cannot be disabled while any
  deployment uses it (`LOCATION_IN_USE`) and can never be decommissioned (`LOCATION_PROTECTED`). A
  deployment uses a location until it is a `removed` tombstone, so deployments in
  `cleanup_pending` and `cleanup_abandoned` still hold it.
- **Satellite.** `POST` `/models/runtime/locations` attaches a location to a platform satellite and
  answers 202 while the location is `registering`. A satellite location is two records written in
  one transaction in home: the `model_runtime` extension on the satellite record, which holds the
  infrastructure references once (the model location role, a dedicated external id, never the
  satellite's own, the status-delivery role, agent and gateway identifiers, the signing key and its
  pinned public-key fingerprints, the network profile, the regional artifact and I/O buckets, the
  image repository and the KMS keys), and the `LOCATION#{locationId}` item, which holds only
  placement-facing fields and the satellite reference. The transaction is conditional on the
  satellite being `active` with no extension. Account and Region are read from the satellite
  record, so they exist in one place.
- **Statuses.** `registering`, `probing`, `enabled`, `disabled`, `degraded`, `decommissioning`,
  `cleanup_pending` and `cleanup_abandoned`. A satellite attachment is `attached` or `released`.
- **Reachability.** The location manager in home reaches a location only by assuming
  `{prefix}-{env}-modelctl-{region}-location` in the location account, with the model-location
  external id, a validated source identity (`user.{id}` or `system.{component}`), exactly three
  session tags (`medialake:deployment`, `medialake:location`, `medialake:operation`) and a
  900-second session whose policy allows only invoking the agent. Home may assume a location role
  only in the accounts, or the AWS Organization, named in `models.runtime.locations`.

The home location worker (`modelctl-locations`) runs every 2 minutes and advances each satellite
location by one step:

| Status | Step |
|---|---|
| `registering` | Looks up the Region's S3 prefix list, applies the base foundation (storage, keys, roles and network) through the satellite manager, stages the agent and gateway code, applies the foundation again with the code, writes the outputs into the satellite extension, pins the signing key and adds the location's statement to the home status bus, then moves to `probing`. |
| `probing`, `enabled`, `degraded` | Every 5 minutes, and at once while `probing`, assumes the location manager and then the location role and invokes the agent's `probe`. A healthy location is `enabled`, otherwise `degraded`. An `AccessDenied` on the location role means home's location manager was recreated, so the worker bumps `trust_epoch` and applies the foundation again. |
| Older foundation version | Stages the code again and applies the foundation with it, then resumes probing. |
| `decommissioning`, `cleanup_pending` | The agent verifies an empty registry and empties the buckets and repository. The worker then removes the bus statement and pins, the satellite manager deletes the stack, and one transaction clears the extension and stores the `decommissioned` tombstone with the attachment released. A non-empty registry or an unreachable agent leaves the location in `cleanup_pending` with its satellite attached. |

`PATCH` `/models/runtime/locations/{locationId}` enables or disables a location and changes its
residency and cost tier. `POST` `.../probe` probes now, `DELETE` decommissions, and `GET` `.../health`
and `.../capabilities` read.

### Status delivery

A location's agent sends signed status to the home bus `modelctl-status`. The bus policy has one
statement per location, allowing `events:PutEvents` only from that location's status-delivery role,
only for the four status detail types and the status source. The `status-verifier` Lambda checks
each event. It refuses, with an audit event and a `StatusRefused` metric, an unknown location, an
envelope whose detail type, account or Region differs from the EventBridge event or from the
location's satellite, and an unpinned key fingerprint. It then verifies the ECDSA P-256 signature
against the pinned public key, not against the location's KMS key, so a compromised location cannot
answer for its own signatures. A verified envelope updates its `STREAM#` item only when its
sequence number is greater than the stored one. Equal and smaller sequence numbers are skipped.
Location events that change the location set (`ModelLocationEnabled`, `ModelLocationDegraded`,
`ModelLocationUpdated`, `ModelLocationDecommissionRequested`, `ModelLocationDecommissioned`)
re-plan the models whose placement follows the location set (`followLocationSet`).

For a deployment outside home, the deploy worker receives a `RemoteDriver`. Each driver operation
is sent through the home location worker and the location role to the location agent, which runs the
same driver code from the same registry version with the location's own settings and returns the
result. Only the declared types and methods cross the boundary. Checks that need no platform call
run in home on a local instance of the driver.

### Placement

A placement policy has a `strategy`, `members`, an optional `selector`, `minReady`, a rollout
definition, a failover definition, constraints and `onPartialFailure`.

| Strategy | Rule |
|---|---|
| `single` | One member. |
| `active-active` | Two or more members, all active. |
| `active-passive` | One active member and passive members with distinct priorities. Failover is allowed only for this strategy. |

A member names a location, a driver, a serving profile, an image key, a role (`active` or
`passive`), a `priority` and a `weight`. A selector resolves into explicit members once, when a
preview is created, and confirmation applies the frozen members without resolving again. Each
member must be on a location that exists. On home the driver must be one the deployment may
install, and on a satellite the location must be `enabled` and the driver must run outside home.
`minReady` is at most the member count. Waves must cover every member exactly once. A plan deadline
is at most `PT24H`, and a wave deadline cannot be longer than the plan deadline. Failover has mode
`none` or `before-acceptance`, and `onPartialFailure` is `keep-successful` or `rollback-all`.

Constraints are `allowedJurisdictions`, `allowedResidencyTags`, `maxCrossRegionTransferGBPerDay`,
`maxAddedLatencyMs` and `maxMonthlyCostUsd`. A preview estimates each member:

- **Latency.** From the served version's measured evidence (`p50`, `p95`, cold start). Added latency
  is `p95` plus the transfer `p95` minus the home `p95`. A missing component makes it `unknown`, and
  `maxAddedLatencyMs` refuses a member whose latency is over the limit or unknown.
- **Cost.** `projected_per_month_usd` is one instance running for 730 hours at the on-demand rate, a
  ceiling for a scale-to-zero endpoint. A member without a rate is `unpriced` and adds the
  `COST_UNPRICED` warning. `maxMonthlyCostUsd` refuses a total over the limit, and an unpriced
  member is refused too.
- **Storage and transfer.** Bundle and image storage at the location's Region rates, with the
  bundle counted once per location, and the transfer rate from home per GB.
- **Budget.** A configured budget is compared with the projected platform spend, and a breach needs
  an acknowledgement on the confirming call.

A preview that would leave fewer than `minReady` members ready records the warning
`MIN_READY_VIOLATION`.

### Rollouts

A rollout is created by a confirming call and moves through `running`, `baking`, `aborting`,
`rolling_back`, `rollback_failed`, `completed`, `aborted` and `rolled_back`. The first five are
open. Its operation is `install`, `upgrade`, `add-deployment` or `placement`. A wave names member
location ids, or `"*"` for every member no earlier wave named, and has an optional bake period and
a deadline. Waves are resolved once, when the rollout is created, so the rollout records the exact
locations each wave touches. The abort rule has `maxFailedDeployments`, `maxErrorRatePct` (0 to 100)
and a `window`.

`POST` `.../rollouts/{rolloutId}/abort` aborts and `POST` `.../rollouts/{rolloutId}/retry` retries. A
rollout that fails to roll back becomes `rollback_failed`, which has no deadline and needs manual
recovery.

### Deployment statuses

A deployment is `queued`, then waits in `waiting_for_artifacts` until the ArtifactSet of its image
is `ready`. The `deploy_model` worker provisions it (`provisioning`, or `waiting_for_capacity` when
the account has no capacity) until it is `ready`. A ready deployment may be `updating` during an
upgrade, and `draining` before removal. A removed deployment stays as a `removed` tombstone. A
deployment may end `failed`, and a deployment whose resources could not be deleted is
`cleanup_pending`, and then `cleanup_abandoned` when cleanup gives up. The full status set is on
[Data model](data-model.md). The model's `aggregate_status` is derived from its deployments, its
open rollout and `minReady`, and no driver writes it.

### Workers and state machines

| Component | Trigger | Role |
|---|---|---|
| `modelctl-api` | API Gateway at `/models/runtime`, and a 30-minute schedule for platform models | The routes of [Runtime models](runtime-models.md). |
| `deploy_model` | Internal commands, the SageMaker endpoint state-change rule, and the 15-minute reconcile schedule | Owns locks, deadlines and status transitions, and drives the driver through `plan`, `provision`, `observe`, `build_descriptor`, `upgrade`, `drain`, `delete` and `probe`. A command that finds the model locked raises, so the asynchronous invocation is retried. After a command leaves a Lambda deployment `provisioning`, or any deployment `draining`, the worker follows it up itself, because those have no state-change event. |
| `modelctl-build` state machine | Started per ArtifactSet by the API | Resolver, image builds per architecture, role manager, staging build under an ephemeral per-run role, and the finalizer. The execution times out after 6 hours. |
| `modelctl-build-resolver` | State machine | Plans the images and whether the bundle is staged. A shipped image gets a content-addressed tag `{id}-{version}-{contract}-{arch}-{sha12}` and is skipped when its stored receipt still holds. A DLC image is never built, must be digest-pinned in an allowed registry (`IMAGE_REGISTRY_REFUSED` otherwise) and has its receipt recorded. |
| `modelctl-build-finalizer` | State machine | Verifies each image build, its output file and the ECR digest, then verifies the staged bundle object by object with exact version, size, checksum and part count. A mismatch sets the ArtifactSet `failed` with `IMAGE_DIGEST_MISMATCH` or `BUNDLE_DIGEST_MISMATCH`. Every path deletes the ephemeral role and hands each waiting deployment to `deploy_model`. |
| `modelctl-preflight` state machine and finalizer | Started by `POST` `/models/runtime/preflights` | Vets a Hub repository or checks the token. See [Runtime models](runtime-models.md). |
| `modelctl-locations` | Every 2 minutes, and on demand | The location lifecycle above. |
| `status-verifier` | The `modelctl-status` bus rule | Verifies signed location status. |
| `home-location` custom resource | Deploy | Writes `LOCATION#home`. |

### Reconcile

The reconcile run starts every 15 minutes and on demand. It performs four steps:

1. It queries the status index for every nonterminal status and acts on each item past its
   deadline: a deployment waiting for artifacts follows the artifact outcome, a `provisioning` or
   `updating` deployment is observed and finished or retried, a deployment waiting for capacity is
   retried with capacity backoff, a `draining` deployment continues its removal, and a
   `cleanup_pending` deployment retries the driver delete after one hour and then every 6 hours. An
   open `running` or `baking` rollout is aborted, and an `aborting` or `rolling_back` rollout
   becomes `rollback_failed` with an alarm. `cleanup_abandoned` and `rollback_failed` carry no
   deadline, so nothing here touches them.
2. It probes every `ready` deployment. A missing or unhealthy one becomes `failed` with
   `RESOURCE_MISSING`. The same pass runs an upgrade's deferred cleanup once its drain window has
   passed.
3. It publishes the gauges that the alarms watch.
4. It lists `{prefix}-{env}-model-*` endpoints through each driver's cleanup adapter and reports
   each one without a table item as `ModelOrphanFound`.

### Foundation resources

`ModelRuntimeStack` owns the `models-runtime` table, the `modelctl-images` repository and the
`modelctl-artifacts` bucket, the `modelctl-runtime-boundary` permissions boundary attached to every
role that the stack creates, the shared SageMaker asynchronous execution role, a restricted S3
gateway endpoint on the isolated model route tables, the shared asynchronous success and failure
topics, the endpoint-state EventBridge rule and the Hub import secret. It never owns a SageMaker
model, endpoint configuration or endpoint. Those are created at runtime under
`{prefix}-{env}-model-*` and registered for teardown. Every name that CDK owns is
`{prefix}-{env}-modelctl-*`.

## Interfaces

| Route | Permission |
|---|---|
| `GET` `/models/runtime/locations`, `/models/runtime/locations/{locationId}`, `.../health`, `.../capabilities` | `platform.locations:read` |
| `POST` `/models/runtime/locations`, `PATCH` and `DELETE` `/models/runtime/locations/{locationId}`, `POST` `.../probe` | `platform.locations:manage` |
| `GET` `/models/runtime/health` | `platform.observability:read` |

## Errors

| Code | Meaning |
|---|---|
| `LOCATION_EXISTS`, `LOCATION_IN_USE`, `LOCATION_PROTECTED`, `LOCATION_NOT_READY` | Location lifecycle refusals. |
| `SATELLITE_NOT_ACTIVE`, `SATELLITE_NOT_PLATFORM`, `SATELLITE_ALREADY_ATTACHED`, `PARTITION_UNSUPPORTED` | The satellite cannot be attached. |
| `SOURCE_IDENTITY_INVALID`, `OPERATION_NOT_ALLOWED` | The source identity of a location session is not `user.{id}` or `system.{component}`, or the location manager may not request the operation. |
| `ROLLOUT_DEADLINE_INVALID`, `ROLLOUT_DEADLINE_EXCEEDED`, `ROLLOUT_ABORTED`, `ROLLOUT_ERROR_RATE_EXCEEDED` | Rollout limits. |
| `UPGRADE_ROLLED_BACK` | An upgrade failed and was rolled back. |

## Limits

| Limit | Value |
|---|---|
| Reconcile interval | 15 minutes |
| Liveness alarm | no reconcile run for 30 minutes |
| Location worker tick | 2 minutes |
| Location probe interval | 5 minutes |
| Location session length | 900 seconds |
| Build state machine timeout | 6 hours |
| Cleanup retry | after 1 hour, then every 6 hours |

## Operations

The metrics namespace is `MediaLake/ModelRuntime` with the service dimension `models-runtime`. Each
alarm fires when its gauge is at least 1 and notifies the platform alarm topic.

| Alarm | Gauge | Meaning |
|---|---|---|
| `rollback-failed` | `RollbackFailed` | A rollout could not roll back and needs manual recovery. |
| `cleanup-pending` | `CleanupPending` | A deployment may still be billing. |
| `resource-missing` | `ResourceMissing` | A ready deployment lost its resource. |
| `failed-over-1h` | `FailedOverOneHour` | A deployment has been failed for more than an hour. |
| `capacity-wait-over-6h` | `CapacityWaitOverSixHours` | A deployment waits for capacity for more than six hours. |
| `past-deadline` | `PastDeadline` | An item passed its deadline. |
| `orphans-found` | `OrphansFound` | An endpoint exists without a table item. |
| `reconcile-liveness` | `ReconcileRuns` | Reconcile published no run, where missing data counts as breaching. |
| `status-refused` | `StatusRefusals` | The status verifier refused an event. |

`openwiki/runbooks/runbook-runtime-models.md` covers each alarm, token rotation, catalog removal
and release rollback, and `openwiki/runbooks/runbook-runtime-model-locations.md` covers locations.

## Related

- [Runtime models](runtime-models.md)
- [Policy and routing](policy-and-routing.md)
- [Architecture](architecture.md)
