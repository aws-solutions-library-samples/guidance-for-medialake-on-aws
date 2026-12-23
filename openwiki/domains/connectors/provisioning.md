---
type: Domain Topic
title: Connector provisioning
description: How the Connectors service builds and removes the AWS resources of a connector, in this account or a satellite, and how the role boundary caps each Worker.
status: draft
owners:
- media-platform
sources:
- id: provisioning-flow
  title: backend/src/connectors/api/provisioning_flow.py
  resource: ../../../backend/src/connectors/api/provisioning_flow.py
- id: provisioning-worker
  title: backend/src/connectors/api/provisioning_worker.py
  resource: ../../../backend/src/connectors/api/provisioning_worker.py
- id: provisioner
  title: backend/src/connectors/api/provisioner.py
  resource: ../../../backend/src/connectors/api/provisioner.py
- id: role-boundary
  title: backend/src/connectors/api/connector_role_boundary.json
  resource: ../../../backend/src/connectors/api/connector_role_boundary.json
- id: managed-intake
  title: backend/src/connectors/api/managed_intake.py
  resource: ../../../backend/src/connectors/api/managed_intake.py
- id: manage-connectors
  title: backend/src/connectors/api/routes/manage_connectors.py
  resource: ../../../backend/src/connectors/api/routes/manage_connectors.py
- id: satellite-mapping
  title: backend/src/connectors/domain/satellite_mapping.py
  resource: ../../../backend/src/connectors/domain/satellite_mapping.py
- id: satellite-directory
  title: backend/src/connectors/infra/satellite_directory.py
  resource: ../../../backend/src/connectors/infra/satellite_directory.py
- id: naming
  title: backend/src/connectors/domain/naming.py
  resource: ../../../backend/src/connectors/domain/naming.py
- id: connectors-service-stack
  title: infra/stacks/connector_service_stack.py
  resource: ../../../infra/stacks/connector_service_stack.py
---

# Connector provisioning

## Overview

Creating a connector writes its record and then provisions its infrastructure: a Worker
function, an ingestion queue, a dead-letter queue, an event route, a role, an alarm. Creating takes about 30 seconds and API Gateway cuts a request at 29,
so every type is created asynchronously. `POST /connectors` validates, writes the record with
status `provisioning` and a `provisioning` block, fires the provisioning worker
(`InvocationType=Event`) and answers **202** with the connector. The worker runs one
implementation, `provision_connector_infrastructure`, on the five-minute background profile, and
the managed-intake seeder, `POST /connectors/{connectorId}/provision` and the upgrade path run
the same code. The outcome is on the record (`status`, `provisioning`); a push on the realtime
channel tells a client sooner.

### Provisioning progress

The record's `provisioning` block (served camelCase by `GET /connectors` and
`GET /connectors/{connectorId}`):

| Field | Meaning |
|---|---|
| `state` | `running`, `succeeded` or `failed`. |
| `step`, `totalSteps` | 1-based step in progress (the last one reached once the run ended), and the fixed total. |
| `stepKey` | Stable id of that step. |
| `stepKeys` | Every step key of the run in order, so a client can name all steps up front: `stepKeys[step - 1] == stepKey`, length `totalSteps`. Empty on a record written before it existed. |
| `startedAt`, `updatedAt` | ISO-8601. |
| `error {code, message}` | Only when `failed`. |

Steps: `record` (settings saved; step 1, done when the 202 is sent), the building steps of the
shape's plan by function name (`QUEUE_PLAN`: `dead_letter_queue`, `dlq_escalator`,
`ingestion_queue`, `s3_event_route`, `queue_worker_role`, `queue_worker_function`,
`queue_trigger`, `bucket_event_notifications`, `upload_cors`, `error_alarm`;
`POLL_PLAN`: `worker_function_queues`, `poll_worker_role`, `poll_worker_function`,
`worker_functions`, `tick_schedule`), then `register` (resources recorded for teardown),
`connectivity` and `finish` (full-sync schedule, status). The bookkeeping steps
(`queue_shape_result`, `poll_shape_result`, `poll_shape_functions_result`) build nothing and are
not counted. `run_plan` calls the hook of the enclosing `step_hook` with each building step's key
before it runs; the flow's hook writes the block and publishes the frame.

Before each step the worker writes the block, then publishes `connector.provisioning` on
`connectors:tenant:{tenantId}`, coalesced by connector id: `{connectorId, status, state, step,
totalSteps, stepKey, stepKeys, updatedAt, error?}`. A frame that cannot be published is logged and does not
fail the run. On success one write sets the final status (`active`, or `inactive` when the
connectivity gate fails) and `state: succeeded`. On failure the status is `error`, `state` is
`failed` with the error, and what was built is rolled back.

A run is **claimed** once. The create and retry routes mint a `run_id` into the block and pass it
in the invocation; the worker's first write is conditional on that run being `running` and not yet
claimed, so a second delivery, a Lambda retry, a run the stall sweep failed and a request a newer
retry replaced all do nothing. A failed run is not retried by Lambda (the user retries it); the
managed-intake seeder, which has no run id, still raises so Lambda retries, and its `failed`
block can be claimed again.

A run with no update for 15 minutes is marked `failed` with `PROVISIONING_STALLED` by the
liveness probe's scheduled sweep (every five minutes), which also publishes the frame. The probe
skips a running connector otherwise. `POST /connectors/{connectorId}/provision` takes over a
stalled run before the sweep reaches it.

#### A create still provisioning during erasure

A tenant erasure does not delete under a run that is building: when a connector's run is `running`
and updated within the 15-minute stall window, the erasure worker requeues its message with a
60-second delay and looks again; a stalled run is torn down as it is. A run that outlives that
check stops itself. Each step writes the `provisioning` block with a write that is conditional on
the connector's row existing, and the write that records the plan's output and the full-sync
schedule are checked the same way. When the row is gone (the erasure deleted it) the run raises
`ConnectorErased` before the next step creates anything, deletes what it built with the same
teardown a connector delete uses (the plan's own rollback, then the registry rows and the record's
resource names), removes the sync schedule, and stops. The provisioning worker answers
`skipped` / `CONNECTOR_ERASED` and writes nothing to the record; no store webhook is requested for
a connector that is gone.

Each resource of a build is recorded for the sweeper (runtime registry `RUNTIME_RESOURCE` rows, `service =
connectors`) the moment its plan step makes it, not at the `register` step, so a build that is
killed part-way leaves rows for what it made. A failed in-process build deletes what it made and
removes those rows, except what it could not delete. A retry of a failed or stalled run, and a delete
of a connector that never finished building (no `lambda_function_name`), first delete what the rows
name (`clear_unfinished_build`), by the connector's own resource names, and remove the rows. The
`register` step then writes the full set again (idempotent, with ARNs). A satellite's resources are
not recorded this way.

### Commands while a run is in progress

While `status` is `provisioning`, sync, source sync, source routes, settings (`PATCH`),
upgrade, rollback, enable, disable, webhook activate and rotate, the connectivity test and
`rotate-external-id` answer `409 CONNECTOR_PROVISIONING`; so does `DELETE`. A `failed` connector
(status `error`) can be deleted. `POST /connectors/{connectorId}/provision`
(`connectors:create`) retries a `failed` run: `202`; `409 CONNECTOR_PROVISIONING` when one runs,
`409 ALREADY_PROVISIONED` when the connector has a Worker, `409 NO_WORKER_VERSION` when no version
is published. The write that starts the retry is conditional on the record as read, so of two
retries one wins.

`Idempotency-Key` (or `X-Idempotency-Key`) on `POST /connectors` returns the first answer, now
a `202` body, for the same key, so a client that timed out and repeats the create does not make a
second connector.

### Web app

The connector pages under `frontend/src/features/connectors/` are rendered from each type's
declaration. A copying type (`landingBucket` in the catalog) copies into a bucket of its own, so
the wizard has no target pick. The add-source dialog is a lazy tree when the worker's entries carry `parent`. The
sync views follow the engine (`frontend/src/features/connectors/model/sync.ts`: batch, or the
connector's own worker). A lost integration sign-in shows Reconnect
(`frontend/src/shared/components/integrations/IntegrationSignInState.tsx`). See
[Box connector](box.md#web-app).

A create is asynchronous. The wizard sends an `Idempotency-Key` (one per wizard open), takes the
`202`, and opens the new connector's page. For every type, that page shows a progress panel
(`frontend/src/features/connectors/components/ConnectorProvisioningPanel.tsx`) while `status` is
`provisioning`. A failed run shows its error with Retry (`POST /connectors/{id}/provision`) and
Delete.

The connectors layout mounts one realtime subscription on `connectors:tenant:{tenantId}`
(`frontend/src/features/connectors/hooks/useConnectorQueueLive.ts`) for two frame types:
`connector.queue_stats` (queue and dead-letter gauges) and `connector.provisioning` (the step of a
connector being created: `status`, `state`, `step`, `totalSteps`, `stepKey`, `error`). Both patch
the connector list and detail caches in place. A `provisioning` frame that ends the run also
refetches the connector, because the record is the truth. While the socket is not delivering, the
detail page reads `GET /connectors/{id}` every 3 s for a connector in `provisioning`, and the
layout invalidates the connector caches every 30 s.

## Rules and behaviour

### Resource set

Every name below starts with `{prefix}-{env}-connector-{shortId}`, where `shortId` is the first
eight characters of the connector id.

| Resource | Name suffix | Properties |
|---|---|---|
| Dead-letter queue | `-dlq` | Retention 14 days, visibility timeout 300 seconds, discovery tags that name the ingestion queue as the replay target. |
| Ingestion queue | `-ingestion` | Visibility timeout 1,800 seconds (six times the Worker timeout), retention 14 days, redrive to the dead-letter queue after 3 receives. |
| Route | `-rule`, or EventsV2 subscribers of that name | Delivers the bucket's S3 events to the ingestion queue. See [routing](routing.md). |
| Role | `-role` | Inline policy `-policy`, the role boundary, and the tag `MediaLakeServiceCaller=connector-worker`. |
| Worker | `-ingest` | Python 3.13, arm64, 300-second timeout, 1,024 MB, active tracing, created from the version catalog artifact. |
| Event source mapping | none | Ingestion queue to the Worker, batch size 10, partial batch failures reported. |
| Error alarm | `-error-alarm` | `Errors` of the Worker, sum over 300 seconds, above 5, publishes to the connector health topic. |

The Worker's environment carries `CONNECTOR_ID`, `TENANT_ID`, `DEPLOYED_VERSION`,
`PLATFORM_API_BASE_URL`, `EVENT_BUS_NAME`, `EVENT_BUS_ARN`, `CONNECTOR_CONFIG`,
`VERSION_RETENTION`, `HUMAN_REVIEW_TABLE` and `CHECKSUM_COMPUTE_QUEUE_URL`. The role is created
first and the service waits ten seconds for IAM propagation before it creates the function.
Bucket EventBridge notifications are enabled on the bucket. A `read_write` connector on a
customer bucket also receives one CORS rule, identified by `medialake-uploads-{connectorId}`,
merged with the bucket's existing rules; its allowed origins come from
`UPLOAD_CORS_ALLOWED_ORIGINS` and default to `*` when the variable is unset. A managed bucket
gets no CORS rule, because the deployment declares it.

The alarm is best effort: a failure logs a warning and the
connector still provisions. Every other step is required. When a required step fails, the
provisioner deletes every resource it created, re-raises the original error, and the connector
record is marked `error`.

### The landing shape

A type whose template declares `landing_bucket` is built in a third shape, from the steps of the
queue shape and the poll shape. `plan_keys_for` chooses the shape from the declaration, never
from the type's name. The connector copies objects into a bucket Media Lake makes for it, and a
published S3 package (pinned by the declaration, for example `s3` 1.1.0) registers each copy
as an asset.

| Order | Step | Notes |
|---|---|---|
| 1 | Landing bucket | `{prefix}-{env}-connector-{shortId}-x{7 hex}`, in this deployment's account and Region. Block all public access, a bucket policy that refuses plain HTTP, SSE-KMS with a bucket key, versioning on, EventBridge notifications on, a lifecycle rule that aborts unfinished multipart uploads after 7 days, and tags for the connector, tenant and `ManagedBy`. |
| 2 to 4 | Dead-letter queue, escalator, ingestion queue, the route from the bucket, the queues of the declared worker functions | As in the queue and poll shapes. |
| 5 | One role | `-role`, with the union of the ingest and control grants. S3 access is the landing bucket only; no other bucket is reachable. |
| 6 to 8 | Ingest function (`-ingest`, the pinned S3 package, fed by the ingestion queue), control function (`-poll`, the type's own worker), declared worker functions | The record's `lambda_function_name` is the control function; the ingest function is `ingest_function_name`. The ingest function's `CONNECTOR_CONFIG` holds only an empty `prefixFilter` and the type's `dedupStrategy`. |
| 9 | Hooks queue, public endpoint and key | Only for a type that declares both `notify` and `setup` (`declaration.endpoint_made_at_create`): its events are always on. A landing type with `notify` and no `setup` skips this step and has the ingest-mode store-webhook lifecycle as a poll-shape type does: the endpoint, hooks queue, key and a hooks mapping on the control function are made when `ingestMode` is `webhook` (activation runs after the create run) and removed when it is turned off. Pause and resume move the ingest trigger, the tick and, when it exists, the endpoint together, then ask the worker for `webhook_pause` or `webhook_resume`; delete is the plain landing delete, which removes the endpoint, hooks queues, key and mapping with the rest. The endpoint's profile and its `webhook.context` (audience and sender, rendered from the endpoint's own address and the settings) come from the declaration. A key secret is made only when the type's `setup` declares a secret, or it has no `setup`, and the keys are not on an integration. |
| 10 to 11 | Tick schedule, error alarm | |

The run then registers the landing bucket as the connector's storage
(`repository.register_storage`): another connector of the tenant on the same bucket, a
`StorageOverlap`, fails the run with `status: error` and a message naming the bucket, and what
the run built is deleted (the bucket is kept, as on any delete).

A type that declares `setup` ends in `awaiting_setup`: the ingest trigger, the tick schedule and the
endpoint are all turned off, the connectivity check is skipped, and a disabled lifecycle event with reason
`awaiting_setup` is recorded. A passing `POST /connectors/{id}/setup/check` turns all three on
and makes the connector `active`; for a landing type it also starts one `count` sync as the
system (`triggered_by: system`; the code path of `POST /connectors/{id}/sync` with `mode: count`),
so the first pass counts without a click (E19). The connector's status reads `syncing` until the
count reports. A count that cannot be started never undoes the activation: it is logged and the
check's answer carries one more row, `{name: "count", status: "warn", code: "COUNT_NOT_STARTED"}`.
A check on an already active connector, or one that fails, starts nothing. A type without `setup` ends `active` through the usual
connectivity gate, which for a landing connector reads the bucket's own EventBridge setting. The
settings a type's `setup.outputs` names (typed back by the customer after they deploy their side)
are not required while a run builds a connector, nor while it is `awaiting_setup`.

The provisioner needs nine bucket actions on `arn:aws:s3:::{prefix}-{env}-connector-*`: create,
versioning, encryption, public access block, policy, tagging, lifecycle, notification and
`s3:DeleteBucket` (only to delete an empty bucket that the failed run itself created).

### What the customer is shown: the setup view and the template download

`GET /connectors/{id}/setup` builds its answer from the type's `setup` block alone
(`domain/setup_view.py`). A `from` fact that does not exist yet, or a value that needs the
issuer address when the deployment has none, answers `409 SETUP_UNAVAILABLE`.

**The issuer fact.** `oidc_issuer_url` is the issuer address of AWS outbound identity
federation. The API reads it from the SSM parameter
`/{prefix}/{env}/connectors/outbound-oidc-issuer`, which the stack writes only when the
deployment turned the feature on (see [Deployment facts in SSM](#deployment-facts-in-ssm)).
It is used only when it is an `https://` address with a host, no white space, at most 512
characters. Empty or malformed, a declaration that uses it gets `409 SETUP_UNAVAILABLE` with
the message "This deployment has not turned on AWS outbound identity federation ...". The
variable is set by the deployment switch ([below](#deployment-switch-for-outbound-identity-federation)).

**The template download (kind `file`).** `GET /connectors/{id}/setup/template` (permission
`connectors:read`, the caller's tenant, 404 for another tenant's connector) answers the type's
customer template as the JSON document itself, with `Content-Disposition: attachment;
filename="medialake-<type>-<shortId>.json"` and `Cache-Control: no-store`.

| Rule | Behaviour |
|---|---|
| Type without `setup`, or `setup.kind` not `file` | `409 SETUP_NOT_SUPPORTED` |
| A fact missing, or no issuer | The same `409 SETUP_UNAVAILABLE` as `GET /connectors/{id}/setup` |
| The version published no template | `409 SETUP_UNAVAILABLE` |
| The object store cannot be read | `502 SETUP_TEMPLATE_READ_FAILED` |
| Template cannot be filled (a declared value has no parameter, a value is aimed at a `secure*` parameter, a declared secret is not a `secure*` parameter, not a JSON object, over 256 KB) | `500 SETUP_TEMPLATE_INVALID`, logged with the reason |

`domain/setup_template.fill_arm_template(template, values)` sets
`parameters[name].defaultValue` for exactly the names in `setup.values` and leaves every other
parameter alone. It never sets a default on a `securestring` or `secureObject` parameter, and it
removes one the published file carries. The names in `setup.secrets` stay without a default, so
the answer holds no key.

**Where the file comes from.** A type's package keeps its file in its version folder, at
`extensions/connectors/<type>/<version>/customer/template.json`.
The connector build project publishes it beside the worker package, under the fixed key
`connectors/<type>/<version>/<hash>/customer/template.json` (the directory of the catalog
entry's `s3_key`), before the catalog write. The build fails when the file is not a JSON object
with a `parameters` object within 256 KB. A version without the file publishes nothing. The API
reads it with the `s3:GetObject` grant it already has on `connectors/*` of the artifacts
bucket; no grant was added.

**`template.download` in the view.** For kind `file` it is `true` only when the file exists for
the connector's deployed version. The cheapest place to know is the object store itself: the
catalog entry the route already reads holds the artifact's address, so one `HeadObject` on the
derived key answers it. A store error shows `false` and is logged. A kind `git` view never
looks at the store.

**Showing a setup key once.** A type's `setup.secrets` names the values the customer must paste
into their template (the Azure `eventKey`). A stored key is never read back to a person.
`POST /connectors/{id}/setup/secret` (permission `connectors:update`, body `{"name": "<a
declared secret>"}`) makes a NEW key and answers it once. The API does not touch the key secret:
it asks the connector's worker for `{"action": "setup_secret", "name": ...}`, and the worker
makes the key and writes it with the connector's own role.

| Case | Answer |
|---|---|
| Another tenant's, a deleted or an unknown connector | 404, and the worker is not asked |
| The type declares no `setup`, or no secret of that name, or the body has no usable name | `409 SETUP_NOT_SUPPORTED` |
| A body that is not JSON | `400 VALIDATION_ERROR` |
| The connector is being built | `409 CONNECTOR_PROVISIONING` |
| The worker says an earlier new key is under a minute old | `409 SETUP_SECRET_BUSY` (the worker wrote nothing) |
| The worker cannot be reached or refuses for another reason | `502 SETUP_CHECK_WORKER_ERROR`, as the setup check |
| The worker answers a wrong shape (not exactly `name`, `value`, `previousValidUntil`; another name; a `value` that is not text of 16 to 256 characters; a `previousValidUntil` that is not whole epoch seconds) | `502 SETUP_CHECK_ANSWER_INVALID`, and the bad answer is not logged |
| Made | `200`, the usual `data` envelope `{"name", "value", "previousValidUntil"}` with `previousValidUntil` as ISO 8601 UTC with a `Z`, and `Cache-Control: no-store` |

The route answers in `awaiting_setup` and on a working connector alike. The old key keeps
working until `previousValidUntil` (24 hours); only the newest key and the one before it are
kept, so a second new key inside that time ends the oldest at once. A new key can take up to 60
seconds to start working (the endpoint's cache time).

The value is in the response body and nowhere else: not in a log line, a trace, a metric, an
event or a record. The route writes no row, publishes no event and does not use the idempotency
store. It writes one audit log line (user id, tenant, connector id, the secret's name and an
outcome word, never the value) and adds one count metric, `CreateConnectorSetupSecret`.
`parse_setup_secret` keeps the value out of the parsed answer's `repr`. The route turns the
tracer's response capture off (`@tracer.capture_method(capture_response=False)`), and the API
function ships with `POWERTOOLS_TRACER_CAPTURE_RESPONSE=false`, which also turns off the
`handler_response` summary the shared API middleware would otherwise put in the X-Ray segment
(the summary redacts by key name, and a key under the name `value` would not be masked).

**Body logging is off for every `POST` under `/connectors/`.** The API stage logs every request
and response body (`data_trace_enabled=True`) except on the routes listed in
`ApiGateway.NO_DATA_TRACE_RESOURCE_PATHS` and `NO_DATA_TRACE_ROUTE_METHODS`. The connectors API
is mounted as `/connectors` and `/connectors/{proxy+}`, with no explicit resource below it, and a
method setting cannot target one route below a proxy. So `"/connectors/{proxy+}": ("POST",)` is
in `NO_DATA_TRACE_ROUTE_METHODS`, as `/assets/{proxy+}` is, and every `POST` below `/connectors/`
loses body logging. The other methods, and the root `/connectors` (list, create), keep their
trace. The method setting restates the stage's logging level, metrics and throttling and only
turns `DataTraceEnabled` off. Without this exception the new key would be written to the
execution log group.

### Connector types and declared settings

A connector type is content: its published version in the version catalog carries a template, and
the template declares the connector's settings. The service, the provisioner and the create
wizard read a type's settings from the declaration, not from code written for that type.

A template declares these items:

| Item | Meaning |
|---|---|
| `parameters` | The connector's own settings, in the platform's parameter language (`shared_utilities.parameters`), which node manifests also use. |
| `source_parameters` | The settings each selected source carries. A source may override every one of them. |
| `immutable_parameters` | Top-level settings fixed when the connector is created. |
| `capabilities` | What the Worker answers, from a closed set: `browse`, `notify`, `poll`, `sync`, `read_range`, `upload`, `sources`, `create_derived_asset_sources`, `publish_events`, `source_preview`, `cleanup` and `stats`. `stats` means the worker answers a read-only summary of its own state, served on `GET /connectors/{id}/stats` ([Box connector](box.md#stats)). `cleanup` means the worker prepares for the connector's deletion ([Cleanup before delete](lifecycle.md#cleanup-before-delete)); its role then also gets `dynamodb:UpdateItem` and `DeleteItem` in the connector's own partition (`owns_state`; no `BatchWriteItem`, which the permissions boundary does not allow, so a sweep deletes row by row). |
| `published_events` | The detail types a worker with the `publish_events` capability may put on the platform bus (TAMS 1.1.0). The role's `events:PutEvents` is conditioned on exactly these, with source `media-lake.connectors`. A name must be a connector-owned event (`CONNECTOR_DETAIL_TYPES` in `backend/src/connectors/domain/published_events.py`), listed once, and the capability must be declared; anything else makes the declaration invalid, so another domain's events cannot be granted from a template. A version that declares none (TAMS 1.0.0) keeps the per-type table in that module, so it works unchanged. |
| `webhook` | `{profile, signing_keys_from}`, needs `notify`: the webhooks service's endpoint profile of the type, and the integration reference whose secret holds the keys the sender signs with. With it the platform makes no per-connector key secret: the endpoint reads that integration's secret (named by its resolve answer), the worker gets no `WEBHOOK_KEY_SECRET_ARN`, a rollback or a switch back to polling never deletes a secret, and key rotation is refused with `WEBHOOK_KEY_ON_INTEGRATION`. Without it a `notify` type gets the TAMS behaviour. See [Box webhook mode](box.md#webhook-mode). |

The TAMS connector has two versions with the same settings, capabilities and resource names:
1.0.0, and 1.1.0, a refactor with no change to what ingest does (see [versions](versions.md)).
Both are served by the same platform code. The only template difference the platform reads is
`published_events`, declared by 1.1.0.

The form and the JSON Schema that validates the settings are generated from the one declaration.
The schema refuses unknown keys at every depth. A setting set to `null` means not set, unless the
parameter is nullable. A template that declares `parameters` must also declare `capabilities`. A
published version without `parameters` is reported as undeclared, and a connector on it cannot
change its settings.

`GET /connectors/catalog` serves the newest available version of every connector type, with its
name, description, release date, parameters, source parameters, capabilities, immutable
parameters, generated schemas and defaults. The create wizard renders its tiles and its settings
form from this response. The route needs the `connectors:list` permission.

The S3 connector, version 1.0.0, declares `bucketName`, `bucketRegion`, `bucketAccountId`,
`prefix`, `iamRoleArn`, `uploadPermission`, `prefixFilter`, `dedupStrategy`, `maxConcurrency`,
`fullSyncSchedule` and `importHistory`, and the capabilities `browse`, `sync` and `upload`. Its
immutable settings are `bucketName`, `bucketRegion`, `bucketAccountId`, `prefix`, `iamRoleArn` and
`uploadPermission`. The deduplication strategies are `link_and_review` (default),
`link_auto_accept`, `independent_copy`, `merge` and `prevent`.

### No copy target

A type that copies files from another system declares `landing_bucket` and copies into a bucket
Media Lake makes for each connector (see the landing shape above), so no connector is another's
target. The `copy_target` block, the `COPY_TARGETS` registry rows, `GET
/connectors/{id}/copy-targets`, the target checks and the `CONNECTOR_TARGETED` delete guard no
longer exist, and a poll role has no S3 grant: the copy engine's object actions
(`COPY_ENGINE_OBJECT_ACTIONS`) are granted on the landing bucket only, in the landing connector's one
role. A copy's tags count only when they name the registering worker's own connector (see
[Connector ingest](../assets/ingest.md)).

### How settings reach the worker

The validated settings of a connector are given to its Worker as one environment variable,
`CONNECTOR_CONFIG`, in compact JSON. The environment is the one channel that reaches every
Worker, including a Worker in another account that cannot read the connectors table.

- Provisioning sets the variable. Every settings change and every upgrade sets it again, against
  the Worker wherever it runs: the primary account, another Region or a satellite account.
- The push keeps every other variable and removes the variables that carried settings before the
  declared model: `PREFIX_FILTER`, `DEDUP_CONFIG` and `QUOTA_CHECK_FALLBACK`.
- Lambda limits a function's environment to 4,096 bytes, measured as its variables object in
  compact JSON. Settings above 3,000 bytes are refused at validation with `INVALID_CONFIG`,
  where a person can still fix them. The whole environment is checked again where it is written.
- A landing type's `LANDING_BUCKET` is written once, at provisioning. Every later environment
  write reads the Worker's current variables and changes only what it names, so it survives a
  settings push (`push_worker_config`), an upgrade and a rollback (`deploy_connector_version`,
  which also writes it to the declared copy function) and a role refresh (which writes the policy,
  not the environment). Tests pin each of these paths.
- A push raises on failure, so a caller can report that the record and the Worker differ.
- The settings are not secrets. Credentials stay in integrations.

### Same account and satellites

The route that creates a connector decides where its resources live before the record exists:

- A bucket in this account and Region uses this account's provisioner.
- A bucket in this account and another Region uses a provisioner for that Region. When no
  satellite serves the Region, the request's Region is kept.
- A bucket in another account must match an active satellite of the tenant, read from
  `GET` `/config/settings/regions`. With no match, creation is refused with
  `400 UNSUPPORTED_REGION` and no record is written. The error lists the available satellites.

For a satellite, the provisioner assumes the satellite's provisioning role with its external id
and creates everything through it. A connector that the primary provisioner does not serve
differs from a same-account, same-Region one:

- A satellite connector or a connector in another Region has no layers, no Human Review table
  grant and no checksum compute queue. The Worker falls back to its dead-letter queue for
  terminal failures and registers objects without an asynchronous hash.
- A satellite connector and a connector in another Region use a classic rule, because an
  EventsV2 subscriber's target must be in the subscriber's own account and Region.
- A route has a queue-statistics target only when the statistics queue is in the connector's
  account and Region.
- A satellite connector's dead-letter queue is not attached to the platform escalator, because
  the escalator is in the primary account.
- A satellite connector's role carries no boundary. The satellite account caps its own roles.
- `partIngest` is refused for a satellite connector: the provisioning flow raises, and the
  caller receives `PROVISIONING_FAILED`.

The Worker code is read from the `artifacts` bucket (`connectors/` prefix) and uploaded as a zip file when the target is
a satellite or another Region.

### Connectivity gate

After provisioning, the flow confirms that EventBridge notifications are configured on the
bucket and runs `connectivity_passed`. A pass sets the connector `active` and clears its status
message (a failed full-sync schedule leaves its message there). The status and the run's
`succeeded` block are one write. A failure disables the ingestion event source mapping and leaves the connector
`inactive` with `connectivity_passed: false`, so no object is ingested until the connector is
tested and enabled. A status change made by the gate records `ConnectorEnabled` or
`ConnectorDisabled` with the reason `connectivity`.

`POST /connectors/{connectorId}/test` runs the same checks on demand and returns `passed`,
`canAssumeRole`, `canListBucket`, `canReadObjects` and `eventBridgeConfigured`, with a hint for
every failed step.

### Asynchronous provisioning worker

The worker accepts `{tenantId, connectorId, userId, runId}`, or `{action: "seed_managed_intake",
tenantId, bucketName, bucketRegion, seedRevision}`. It is idempotent:

- A missing identifier returns `rejected` without retry.
- A connector whose record is missing returns `skipped`.
- A connector that already has a Worker returns `already_provisioned` after it re-applies the
  role's current policy and boundary.
- A delivery whose run is not the one the record names, or that was already claimed, returns
  `skipped` (`NOT_CLAIMED`).
- A provisioning failure sets the status `error`, the message and the `failed` block, and returns
  `failed` without raising when the run came from the API (the user retries). Without a `runId`
  (the seeder) a retryable failure raises so Lambda retries. `NO_WORKER_VERSION`, undeclared
  versions and invalid settings never raise.
- After success, a webhook-mode connector's store webhook is requested
  (`request_webhook_activation`), as the create route did before.

The worker also accepts `{action: "upgrade", tenantId, connectorId, targetVersion, userId}`, which
does what `POST /connectors/{connectorId}/upgrade` does for a caller that is not a person.

### Managed intake connector

A custom resource in the stack invokes the provisioning worker with `seed_managed_intake` on
every deploy that changes its `SeedRevision`. The worker creates one connector on the platform's
uploads bucket through the same repository path as `POST /connectors`: the record, the storage
registration and `ConnectorCreated` in one transaction. Its id is a version-5 UUID of the tenant
and bucket, so every deployment names the same connector and the Uploads service derives the
same id without reading this domain's table.

The record has ownership `managed`, the `uploadPermission` setting `read_write`, status `inactive` until
the connectivity gate enables it, no prefix, and the marker `seededBy`. A later seed refreshes
the descriptive fields it owns (name, description and settings)
and records `ConnectorUpdated` when they change. A record an operator changed is left alone. A
managed connector cannot be deleted.

### Teardown

`DELETE /connectors/{connectorId}` deprovisions through the provisioner that reaches the
connector's account, including a satellite that is not active. Teardown removes, in this
order: the event source mappings, the Worker, the EventsV2 subscribers, the rule and its
targets, both queues, the alarm, Media Lake's tier lifecycle rules,
Media Lake's CORS rule, and the role. A failure at any step logs a warning and the sequence
continues. A connector whose build never finished has no resource fields on its record: teardown
reads its registry rows instead (see Provisioning progress). Every runtime resource is registered at provisioning for the Deprovision service's
sweeper, so a resource that teardown missed is still removed when the deployment is deleted;
see [Deprovision](../deprovision/overview.md).

A landing connector's teardown also removes the ingest function and its log group, the hooks
queue, dead-letter queue and mapping, the public endpoint and the key secret
(`provisioning_flow.landing_teardown_resources`). **The landing bucket is kept.** Its objects
are the copies the connector's assets point at, so no delete, sweep or deprovision path deletes
it. `DELETE /connectors/{connectorId}` records the bucket in the runtime resource registry under
the keep-only type `s3_bucket` and lists it in the answer as
`kept: [{resourceType: "s3_bucket", physicalId}]`, so the person knows it still exists. The
registry row stays for good: the Deprovision sweeper lists a keep-only row as kept and neither
deletes the bucket nor removes the row. The only
`delete_bucket` call in the connectors service removes an empty bucket that a failed create
made itself.

### Pause, resume and upgrade of a landing connector

Pause turns off the public endpoint, the ingest trigger (the event source mapping of the ingest
function) and the tick schedule; resume and a passing setup check turn all three on. Pausing
closes the endpoint first and resuming opens it last. A step that fails puts the earlier ones
back and answers `502 CONNECTOR_TRIGGER_FAILED` (or `409 CONNECTOR_TRIGGER_PENDING` while the
mapping is changing state), the record keeps its old status, and the same request can be sent
again. `awaiting_setup` refuses pause and resume. `PATCH /connectors/{id}` with a `status` does
the same.

An upgrade or rollback of a landing connector moves the control function, the declared worker
functions and the ingest function together, and writes the role policy again first. The ingest
function goes to the package the target version's declaration pins; the record keeps it as
`ingest_deployed_version`. A target whose pinned ingest package is not published is refused with
`409 NO_INGEST_VERSION` before the role, any code or any function changes, and a target that no
longer declares a landing bucket is refused with `409 TARGET_HAS_NO_LANDING_BUCKET`.

### Role boundary

Every same-account connector role carries the managed policy
`{prefix}-{env}-connector-role-boundary`. The stack renders it from
`backend/src/connectors/api/connector_role_boundary.json`, and a unit test checks every inline
policy the provisioner can emit against that file. The boundary caps a role at S3 object and
bucket access (including deleting an object version), KMS decrypt and data keys through S3,
the connector's own queues, the checksum compute queue,
event publishing to the deployment bus, Asset Service invoke, the Human Review table, the
connector's log groups and X-Ray. It also allows `sts:GetWebIdentityToken`, and only with the
condition `sts:IdentityTokenAudience` equal to `api://AzureADTokenExchange`
(`ConnectorWebIdentityToken`). The boundary only caps: a role holds the action only when its
own inline policy grants it, and that policy grants it only to a type that declares
`identity.web_identity` ([Landing shape](#the-landing-shape)). Any other audience, or none, is
capped. AWS documents the key as multivalued (a request may name several audiences). The
boundary and the per-role policy both use the form AWS's page gives for an Allow:
`ForAllValues:StringEquals` with the one audience, so every requested audience must be that
one, and `Null` `false`, so an audience must be named. A unit test checks that a grant with a
plain `StringEquals`, or without the `Null` check, is capped. This was not tried against AWS.

- The API role may call `iam:CreateRole`, `iam:PutRolePermissionsBoundary` and
  `iam:PutRolePolicy` on a connector role only when the request attaches the boundary. Reading,
  tagging and deleting stay open. No grant removes a boundary.
- Role and `iam:PassRole` grants match `{prefix}-{env}-connector-????????-role`, and function
  grants match `{prefix}-{env}-connector-????????-ingest`. The eight `?` characters match the
  short id, so stack-owned names such as the sync batch role are out of reach.
- A create retry, the provisioning worker's already-provisioned refresh and a version upgrade
  each set the boundary before they write a policy. An unset or malformed
  `CONNECTOR_ROLE_BOUNDARY_ARN` raises `ConnectorRoleBoundaryError` before any IAM call.
- A role created without the boundary keeps its policy and cannot be widened until the next
  upgrade or provisioning-worker run attaches the boundary.
- S3 access in the boundary is any bucket except the platform's own: the statement uses
  `NotResource` with every platform bucket ARN pattern, and one named statement gives the
  managed intake connector the uploads bucket's `user/` and `shared/` roots. The provisioner
  refuses to write a role for a connector on any other platform bucket
  (`PlatformBucketError`), and raises the same error when `PLATFORM_BUCKET_ARN_PATTERNS` or
  `MANAGED_INTAKE_BUCKET` is unset, so it never writes a policy without the check.
- The Worker's inline policy grants object reads on the whole bucket, retrieval
  (`s3:RestoreObject`) on the connector's prefix, and writes only for `read_write` connectors,
  scoped to the prefix. `s3:GetIncompleteUpload` is granted only with `partIngest`.

### Deployment switch for outbound identity federation

A connector type that signs in to the customer's cloud with a token AWS issues for the
connector's role (`sts:GetWebIdentityToken`) needs AWS IAM outbound identity federation turned
on for the account. The deployment config block `connectors.outbound_identity_federation`
(default `false`, `infra/deploy-config.example.yaml`) controls it in `ConnectorServiceStack`.

| Switch | What the stack does |
|---|---|
| Off | Creates nothing. The issuer parameter does not exist. |
| On | Creates one custom resource (`infra/custom_resources/outbound_identity_federation`) whose own role holds exactly `iam:EnableOutboundWebIdentityFederation` and `iam:GetOutboundWebIdentityFederationInfo`. The resource's `IssuerUrl` is written to the SSM parameter `/{prefix}/{env}/connectors/outbound-oidc-issuer`. |

The handler reads the info first; when the feature is off it calls the enable operation (a
`FeatureEnabled` answer from a race counts as success) and reads again. Create and Update do
the same, so it is idempotent. It fails with a clear message when the function's SDK lacks
either operation, when IAM answers an error, or when the issuer is not an `https://` address
within 512 characters.

**Delete does nothing.** The feature is account-wide, and other things in the account (another
stack, another team's workload, a customer's trust that already names the issuer) may rely on
it. A stack delete, a rollback or setting the switch back to `false` leaves it on, and the
resource's role has no disable action. To turn it off, use IAM.

IAM API reference: [EnableOutboundWebIdentityFederation](https://docs.aws.amazon.com/IAM/latest/APIReference/API_EnableOutboundWebIdentityFederation.html)
(returns `IssuerIdentifier`; `FeatureEnabled` when already on) and
[GetOutboundWebIdentityFederationInfo](https://docs.aws.amazon.com/IAM/latest/APIReference/API_GetOutboundWebIdentityFederationInfo.html)
(returns `IssuerIdentifier` and `JwtVendingEnabled`; `FeatureDisabled` when off).

### External id rotation

`POST /connectors/{connectorId}/rotate-external-id` issues a new external id and keeps the
previous one for a grace window of 24 hours, so an assume call that still presents the old id
continues to work. The response carries `newExternalId`, `previousExternalId`,
`previousExternalIdExpiresAt` and `rotatedAt`, and the service publishes
`ConnectorExternalIdRotated`. The customer role's trust policy enforces the two-id window.

### Configuration

The stack passes the API and the provisioning worker one shared environment.

| Key | Meaning |
|---|---|
| `CONNECTORS_TABLE`, `HUMAN_REVIEW_TABLE`, `VERSION_TABLE`, `OUTBOX_TABLE_NAME`, `SYNC_JOB_TABLE` | Table names. |
| `CONNECTOR_ROLE_BOUNDARY_ARN` | The boundary every same-account connector role carries. |
| `ARTIFACT_BUCKET` | Bucket that holds Worker artifacts. |
| `ASSET_API_EXECUTE_ARN` | Execute-API ARN granted to each Worker role. |
| `CHECKSUM_COMPUTE_QUEUE_URL`, `CHECKSUM_COMPUTE_QUEUE_ARN` | The asynchronous hash queue. |
| `CONNECTOR_LAMBDA_LAYERS`, `POWERTOOLS_LAYER_ARN`, `SHARED_UTILITIES_LAYER_ARN` | Layers attached to a same-account Worker. Placeholder ARNs are ignored. |
| `HEALTH_SNS_TOPIC_ARN` | Topic that receives connector alarms. |
| `ESCALATOR_FUNCTION_ARN` | The platform dead-letter escalator. |
| `QUEUE_STATS_TRIGGER_QUEUE_ARN` | Queue that receives the arrival nudge from each route. |
| `CONNECTOR_DELIVERY_ROLE_ARN`, `CONNECTOR_ROUTE_DLQ_ARN` | EventsV2 delivery role and failure queue. Empty where EventsV2 is unavailable. |
| `SYNC_LAMBDA_ARN` | The sync engine that a scheduled full sync starts. |
| `SCHEDULER_ROLE_ARN` | Role that EventBridge Scheduler assumes to start the sync engine. Trusted by the scheduler service in this account's default group, and allowed to start the sync engine only. |
| `UPLOAD_CORS_ALLOWED_ORIGINS` | Comma-separated origins for the upload CORS rule. The stack does not set it. |
| `LANDING_BUCKET_KMS_KEY_ARN`, `OUTBOUND_OIDC_ISSUER_URL` | The stack does not set these. The service reads both facts from SSM (below). Set by hand, either one wins over its parameter. |
| `CONNECTOR_TEMPLATE_REPO`, `CONNECTOR_TEMPLATE_REF` | Where a `git` setup template is read from, shown by `GET /connectors/{id}/setup`. The stack does not set them: the API's own defaults are `aws-solutions-library-samples/guidance-for-medialake-on-aws` and `v2-beta`. |
| `RESOURCE_PREFIX`, `ENVIRONMENT` | Required to rebuild per-connector resource names. |

### Deployment facts in SSM

The API function's environment is at Lambda's 4 KB limit. Lambda checks that limit only when
it creates or updates the function, so a variable too many fails the deploy, not a test. The
first live deploy with the landing connectors failed there by 32 bytes. Two facts are
therefore SSM parameters, read by `backend/src/connectors/infra/deployment_facts.py` when
they are needed:

| Fact | Parameter | Written by |
|---|---|---|
| The key a landing bucket is encrypted with (the core KMS key, the uploads bucket's own) | `/{prefix}/{env}/core/kms-key-arn` | The core stack |
| The outbound OIDC issuer address | `/{prefix}/{env}/connectors/outbound-oidc-issuer` | The connector service stack, only when `connectors.outbound_identity_federation` is on |

A value that was read is kept for five minutes. A parameter that is not there reads as
empty and is asked again after one minute, so a feature turned on by a later deploy is seen
without a new container. A read that fails for another reason is logged and reads as empty:
a landing connector's provisioning then refuses to make the bucket, and the setup view says
federation is not turned on. The API role (which the provisioning worker shares) may read
exactly these two parameters (`ConnectorDeploymentFacts`). A stack test keeps the API
function's environment at least 128 bytes under the limit.

## Interfaces

- Routes: `GET /connectors/catalog`, `POST /connectors`, `POST /connectors/{connectorId}/test`,
  `POST /connectors/{connectorId}/rotate-external-id` and `DELETE /connectors/{connectorId}`, in
  [API](api.md).
- Permissions: `connectors:create`, `connectors:update` and `connectors:delete`.
- Lifecycle events for every status change: [events](events.md).
- Records: the connector item and the runtime resource records, described in
  [lifecycle](lifecycle.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `UNSUPPORTED_REGION` | 400 | A bucket in another account matches no active satellite. |
| `NO_WORKER_VERSION` | 409 | The version catalog has no Worker for the connector type. |
| `UNKNOWN_CONNECTOR_TYPE`, `UNDECLARED_CONNECTOR_TYPE`, `INVALID_CONFIG` | 400 | The create request names a type with no published version, a type that declares no settings, or settings that fail the declaration. See [lifecycle](lifecycle.md). |
| `PROVISIONING_FAILED` | 500 | A required provisioning step failed and was rolled back. The record is marked `error`. |
| `CONNECTOR_STORAGE_OVERLAP` | 409 | The new storage overlaps a connector of the tenant. See [lifecycle](lifecycle.md). |
| `NO_INGEST_VERSION` | 409 | The ingest package a landing type pins is not published. At create the record is marked `error`; on an upgrade or rollback nothing changes. |
| `TARGET_HAS_NO_LANDING_BUCKET` | 409 | An upgrade or rollback target of a landing connector declares no landing bucket. |
| `CONNECTOR_TRIGGER_FAILED`, `CONNECTOR_TRIGGER_PENDING` | 502, 409 | A switch of pause or resume failed or is in transition; the earlier switches were put back. |
| `SETUP_NOT_SUPPORTED` | 409 | `GET /connectors/{id}/setup`, `.../setup/template` or `.../setup/check` on a type with no `setup`; for the template also a type whose `setup.kind` is not `file`. |
| `SETUP_SECRET_BUSY` | 409 | `POST /connectors/{id}/setup/secret` while an earlier new key is under 60 seconds old. The worker's refusal, passed on. |
| `SETUP_CHECK_WORKER_ERROR`, `SETUP_CHECK_ANSWER_INVALID` | 502 | The worker could not run the setup check or make the setup key, or answered in a shape the platform does not accept. |
| `SETUP_UNAVAILABLE` | 409 | A fact the setup needs does not exist yet, the deployment has not turned on AWS outbound identity federation, or the version published no template. |
| `SETUP_TEMPLATE_INVALID` | 500 | The published template cannot be filled in with the type's declared values. Logged with the reason. |
| `SETUP_TEMPLATE_READ_FAILED` | 502 | The artifacts bucket could not be read for the template. |

## Limits

| Limit | Value |
|---|---|
| API function timeout | 35 seconds |
| Provisioning worker timeout | 5 minutes |
| Worker timeout, memory | 300 seconds, 1,024 MB |
| Ingestion queue visibility timeout | 1,800 seconds |
| Queue retention | 14 days |
| Redrive limit of the ingestion queue | 3 receives |
| Wait for the Worker to become active | 30 attempts, 2 seconds apart |
| External id grace window | 24 hours |

## Related

- [Overview](overview.md)
- [Event routing](routing.md)
- [Ingest](ingest.md)
- [Connector lifecycle](lifecycle.md)
- [Worker versions and retention](versions.md)
- [Deprovision](../deprovision/overview.md)
- [Satellite Regions](../../concepts/satellite-regions.md)
