---
type: Platform Concept
title: Node Middleware Multi-Runtime Contract (Observed)
description: Media Lake pipeline nodes run through Python or JavaScript middleware packages.
status: stable
generated: { by: "kiro", at: "2026-12-02T00:17:17.887Z" }
verified:
  - by: process:validate-okf
    at: 2026-09-03T00:00:00+00:00
  - by: process:okf-quality-audit
    at: 2026-09-06T21:36:00+00:00
  - by: process:okf-quality-audit
    at: 2026-09-07T20:01:32+00:00
  - by: agent/kiro
    at: 2026-09-16T19:40:00+00:00
  - by: agent/kiro
    at: 2026-09-25T19:40:00+00:00
  - by: openwiki/0.7.1
    at: 2026-12-22T17:54:42.534Z
sources:
  - id: layers-node-middleware-python-python-medialake-node-core
    title: layers/node-middleware-python/python/medialake_node_core
    resource: ../../layers/node-middleware-python/python/medialake_node_core
  - id: layers-node-middleware-python-tests
    title: layers/node-middleware-python/tests
    resource: ../../layers/node-middleware-python/tests
  - id: layers-node-middleware-js-nodejs-node-middleware
    title: layers/node-middleware-js/nodejs/node_middleware
    resource: ../../layers/node-middleware-js/nodejs/node_middleware
  - id: contracts-events-node-run-started-schema-json
    title: contracts/events/node-run-started.schema.json
    resource: ../../contracts/events/node-run-started.schema.json
  - id: contracts-events-node-run-completed-schema-json
    title: contracts/events/node-run-completed.schema.json
    resource: ../../contracts/events/node-run-completed.schema.json
  - id: openwiki-source-711a6e4dbfe5f1cfc34b64d4
    resource: repo://backend/src/pipelines/workers/async_job_router/correlation.py
  - id: openwiki-source-e8b47c6ef0950fa8d5f92f15
    resource: repo://extensions/nodes/retrieve-offline-media/1.0.0/src/handler.py
  - id: openwiki-source-93d37f95b6a8800d99298964
    resource: repo://extensions/nodes/set-storage-tier/1.0.0/src/handler.py
  - id: openwiki-source-f8cd2f1a0e8e4fcdc3cddd91
    resource: repo://infra/constructs/domain/agent_image_build.py
  - id: openwiki-source-285cc91171dd7db8b663a6fc
    resource: repo://layers/build_config/base_image_lock.py
  - id: openwiki-source-919295747ce7ca1b9cd13d99
    resource: repo://layers/build_config/buildspec-pipeline-node-images.yml
  - id: openwiki-source-70d004a4261c39a8a3a38aeb
    resource: repo://layers/node-middleware-java/src/main/java/com/medialake/node/middleware/NodeHandler.java
  - id: openwiki-source-5b095a9160e008e0bb4a5209
    resource: repo://layers/node-middleware-python/python/medialake_node_core/assets.py
  - id: openwiki-source-be3a41a22d17405d2b7f1f18
    resource: repo://layers/node-middleware-python/python/medialake_node_core/entity_batch.py
  - id: openwiki-source-c1af0c4fcf1507de9551d85d
    resource: repo://layers/node-middleware-python/python/medialake_node_core/events.py
  - id: openwiki-source-5be9721dcafcc9c8f1ba6448
    resource: repo://layers/node-middleware-python/python/node_middleware/async_wait.py
  - id: openwiki-source-6a67924b73857be9533bbf22
    resource: repo://layers/node-middleware-python/python/node_middleware/decorator.py
  - id: openwiki-source-53931c5f2e72da8d3ebed243
    resource: repo://layers/node-middleware-rust/src/decorator.rs
id: concept-node-middleware
owners:
- media-platform
relationships:
- type: relates_to
  target: node-run-started
  evidence: extracted
- type: relates_to
  target: node-run-completed
  evidence: extracted
- type: relates_to
  target: integration-lineage-events
  evidence: extracted
provenance:
  extracted:
  - Python middleware implements context, events, asset/model/http clients, artifacts, metering, variables,
    replay, S3, secrets and media helpers.
  - JavaScript middleware implements corresponding assets, context, errors, HTTP, metering, models, node
    handler, run events, variable resolution, S3 and service URLs.
  - JS runtime_parity.test.mjs and Python/JS lineage tests exist.
  - Both middleware implementations contain NodeRunStarted/NodeRunCompleted publication paths.
  - Both middlewares hold the classification table of contracts/errors/error-classes.json and assert equality.
  inferred: []
---

# Node Middleware Multi-Runtime Contract (Observed)

Media Lake pipeline nodes run through Python or JavaScript middleware packages. Both provide
runtime context, service clients/helpers, error handling and lineage event publication.

## Shared contract surface

- Node-run identity/context
- `NodeRunStarted` and `NodeRunCompleted` event shape
- asset/model/HTTP/S3 access helpers
- metering and error classification
- node-variable resolution

Both runtimes resolve `{{secrets.*}}`, `{{subject.*}}`, `{{assets.*}}` and `{{nodes.*}}`, resolve
the declared subject, provide `credentials` / `external_http` with redaction, and do step replay.
Python additionally contains Map chunk I/O (Map processors are Python-only), async task-token
submission, and the specialized artifact, metadata and faces/shots/voices helpers. Feature parity
is checked capability-by-capability by `runtime_parity.test.mjs`.

## Evidence and parity

- Python tests cover middleware/events/models/assets and replay-related behavior.
- JavaScript tests cover node handler emission, event shape, errors, metering, models, assets, HTTP,
  S3 and runtime parity.
- Event schemas under `contracts/events/` are the enforceable wire contracts.

## Change rule

A cross-runtime contract change requires updating both implementations or explicitly documenting a
runtime-specific capability, then running both middleware suites and consumer conformance. Legacy
middleware prose is not a substitute for parity tests.

## Pattern anatomy — node authoring

### Handler lifecycle (from the JS `nodeHandler` phase markers; Python mirrors it)

1. extract + validate the context block → 2. build `NodeContext` → 3. emit `NodeRunStarted`
(best-effort) → 4. resolve secrets, the declared subject and every config reference, then read
inputs → 4.5 replay re-check → 5. run the user handler under the timeout guard → 6. persist
documents/artifacts (+ replay bookkeeping) → 7. metrics + `NodeRunCompleted` (best-effort) →
8. throw on failure. A failure in ANY phase after 3 takes the same path: `error.json`,
`resolved-config.json`, a failed `NodeRunCompleted`, one `node_run_failed` ERROR log line, and a
class-named raise. In Python the phases are `_phase_*` functions over a shared `_Run`.

### The six canonical error classes (`medialake_node_core/errors.py`)

`NodeThrottledError`, `NodeTransientError`, `NodePermanentError`, `NodeTimeoutError`,
`NodeContractError`, `NodeCredentialError` (+ the catch-all `NodeExecutionError`). The full
classification table — error names, AWS codes, HTTP statuses, Node system codes, the unclassified
lists and the Models Service rule — is `contracts/errors/error-classes.json` (version 2); each
runtime holds the same table in code and a test fails unless they are equal.

### Config variables (`node_variable_resolver`)

Node configs reference upstream outputs via handlebars templates —
`{{nodes.<alias>.output.<path>}}`. **A reference that does not resolve fails the run**
(`UnresolvedReferenceError`, permanent, every miss listed). **`{{prev.*}}` is refused** at runtime
and by the design-time resolver (`VAR_003`): it meant "whichever inbound edge the compiler ordered
first," which silently named a different upstream in fan-ins. Aliases are `[a-z0-9_]{1,32}`
(`PIPE_023`).

### Node extension catalog (`extensions/nodes/`)

**88 node families** with 123 checked-in manifest versions, organized as `<node>/<semver>/` each containing `node-manifest.json` +
`src/` + `tests/` (+ `conftest.py`). Manifest schema (20 keys) covers identity
(`node_id`/`version`/`runtime`), UX (`category`/`title`/`icon`), execution
(`execution_pattern`/`compute`/`max_retries`), semantics
(`deterministic`/`map_compatible`/`write_scope`/`artifact_path`), and wiring
(`consumes`/`connections`/`fields`/`config_schema`/`default_values`).

Measured across all manifest versions: runtimes **python3.13 (119)** vs **nodejs24.x (4)**;
execution patterns `lambda` (105), `eventbridge` (10), `task_token` (3), `human_approval` (2),
`agentcore` (2), `ecs_fargate` (1). A node may declare at most **two** extra layers
(`NODE_ATTACHABLE_LAYERS`: imaging-python, ffmpeg-python) because 3 of Lambda's 5 layer slots are
reserved for middleware/shared/Powertools.

### Entity batch client

`medialake_node_core/entity_batch.py` (`layers/node-middleware-python/python/medialake_node_core/`)
is the one way nodes write entities. `EntityBatchClient` splits operations into chunks, derives a
stable `batch_id` per run, step and chunk, substitutes `$ref` results and posts to
`POST /entities/batch`. `collect-entities` and `materialize-entity-graph` use it.
`submit` raises from the outcomes: a rejection with an input code raises `EntityBatchFailed`
(permanent); rejections that are all service failures (`INTERNAL_ERROR`, `CONFLICT_RETRY`) raise
`EntityBatchRetryable` (transient, the retry replays the same idempotency keys); operations still
not attempted raise `EntityBatchIncomplete` (transient). Each carries the per-operation outcomes,
which `error.json` renders as a table.

### Entity identity

`medialake_node_core/entity_identity.py` is the one normalisation, identity key and fuzzy score
for nodes that turn mentions into entities. It is pure and uses the standard library only.

- `identity_key` builds the `mintKey` a keyed create sends: `identity:v1:{type}:ext:{k}:{v}`,
  `...:name:{n}` or `...:name+{field}:{n}|{v}`. Reserved characters (`%`, `:`, `|`) are
  percent-encoded per component, and a key over 512 characters keeps a 200-character head plus a
  sha256 of the whole key.
- `choose_identity` applies a type's policy. `resolve` keys on the external id, else the name.
  `corroborate` (the default for person types) keys on the external id, else the name plus the
  first `corroborate_with` field that has a value, else nothing (`uncorroborated`). `create` never
  keys.
- `score_candidate` scores one Entity Service entity against a mention. It scores 0 for a
  different type and 1.0 for a shared external id. Otherwise it takes the best of token Jaccard,
  `difflib` character ratio and, for `corroborate`, an initial/surname rule over the names and
  aliases in `comparable` form (titles, legal suffixes, accents and punctuation removed). For
  `corroborate` the score is capped at `link_threshold - 0.01` unless a corroborating field agrees.
- `decide` returns `link` (≥ 0.92 by default), `review` (≥ 0.75) or `create`.
- `is_resolved` maps a resolution outcome to the per-mention `resolved` flag.

### Web search client

`medialake_node_core/web_search.py` is the one way nodes call AgentCore Web Search
(`InvokeWebSearch` on `web-search.v1`). `WebSearchClient` validates the options (1-25 results,
up to 100 included and excluded domains, a published-date window), runs `search_many` on a pool
of 1-10 workers inside a time budget, and classifies faults: `AccessDeniedException`,
`ResourceNotFoundException` and an SDK without the operation trip a breaker (`degraded`) so the
rest of the step does not repeat them; any other error fails one query. Titles and text lose
path-traversal syntax before a node builds a request from them. Result text stays in memory:
`citations` returns `{rank, url, title, publishedAt, domain}` only, and `activate` registers a
`call_recorder.add_filter` hook that replaces each recorded `InvokeWebSearch` result's `text`
with its length in `calls.json`.

### Build & seeding

Node artifacts are built by the CodeBuild constructs
(`infra/constructs/content/pipeline_node_build.py` + `pipeline_node_image_build.py` for container
nodes) under `PipelineNodeBuildStack`; the registry (`pipeline-node-manifest.json`) plus the nodes
service seeder put versions in the `SYSTEM#NODES` catalog, and the pipeline provisioner attaches
built artifacts per deployed pipeline.

**Base images.** Every external `FROM` under `extensions/` is pinned to a digest in
`layers/build_config/base-images.lock.json`, written only by `scripts/bump-base-images.py` and
kept complete by lint gate G20. `buildspec-pipeline-node-images.yml` pulls each pinned digest and
tags it as the reference the Dockerfile names (`base_image_lock.py materialize`), builds without
`--pull`, and fails unless the image's first layers are the pinned base's (`verify-built-on`).
Each image's source hash also covers a `base-image-pins.txt` file (the lock digests plus, for an
image with a `base_image`, the resolved digest-pinned URI of that base) and
`layers/node-middleware-python/requirements.txt`, so a lock refresh rebuilds every image whose
base moved and every image built on a rebuilt base. Agent images (`agent_image_build.py`) are
tagged `src-<sha256 of the source asset hash and the pins>`, and that hash re-triggers their
build. A deployed pipeline keeps the container image it was deployed with until it is redeployed
(`POST /pipelines/{pipelineId}/deploy`).

## Storage tiering helpers

- **`AssetAccessor` storage helpers** (`medialake_node_core/assets.py`): `get_storage(asset_id)`
  (`GET /v1/assets/{id}/storage`), `request_tier(asset_id, tier= | storage_class=,
  representation_id=, include_derived=, dry_run=)`, `request_bulk_tier(request_id=, items=, …)` and
  `get_bulk_tier(bulk_id)` (`/v1/assets/bulk/tier`), `request_retrieval(asset_id, rep_id,
  retrieval_tier=, days=)`, and `ensure_readable(asset_id, rep_id)` which returns
  `{readable: True, representation}` or posts a retrieval and returns `{readable: False, request}`.
  A 4xx raises **`StorageTierRefusedError`** (`.code`, `.details`), a `NodePermanentError` alias in
  `contracts/errors/error-classes.json` (Python and JS tables agree); a 5xx stays a `RuntimeError`
  (retryable).
- **Nodes.** `set-storage-tier` 1.0.0 (`lambda`, `asset_operations`) takes the shared target
  settings below (it defaults to `scope: representations` with the built-in `source/original`
  purpose, so a plain tier move touches only the source file) and calls the bulk route as the
  service with `requestId = sst-` + the first 24 hex characters of a SHA-256 over the execution,
  the step instance and the Map iteration, so a retried step re-presents the same bulk. It reports
  `item_count`, `queued`, `already_in_class`, `already_readable`, `pending`, `refused[]` and
  `refused_count`, with `item_count` always the sum of the five counts; a real run's counts come
  from the bulk's summary and its service refusals are a count only. `fail_on_refused` fails the
  step. It has no
  `include_derived` setting: that option stays on the Assets route and in the asset page only.
  `retrieve-offline-media` 1.0.0 (`task_token`) takes the same settings, with the same default.
  Exactly one representation must resolve; more than one fails the step and the message says to use
  Map Items. It reads the storage model and passes straight through when the representation is
  readable (it writes its own output envelope and sends `SendTaskSuccess` itself, since a
  `.waitForTaskToken` state waits regardless of the return), else requests a retrieval and parks
  with `submit_async_job(job_type="media-lake.assets", external_ref=request_id,
  timeout_s=<documented high wait + 60 min>)`; the async-job router resumes it on
  `ArchiveRetrievalCompleted` and fails it on `StorageTierRequestFailed` (`correlation.py`:
  `detail.request_id`, status read from the detail-type). Both act as the service identity:
  `assets:tier` and `assets:restore` are in the `pipeline-node` ceiling. `request-download` takes
  the shared settings too and keeps acting for the user who started the run.
  `fail_when_empty` is a setting of `set-asset-state`, `get-asset`, `add-asset-comment`,
  `set-storage-tier` and `retrieve-offline-media` (default true); with it off, no targets is a
  success that changes nothing.

## Asset targets, tenant limits and run context

The asset nodes (`search-assets`, `find-assets`, `get-asset`, `set-asset-state`,
`add-asset-comment`, `send-notification`, `get-entity`, `vector-search`, and the rebuilt
`set-storage-tier`, `request-download` and `retrieve-offline-media`) share three pieces of the
Python layer. The node behaviours are in
[node behaviours](../domains/pipelines/node-behaviours.md#asset-service-nodes).

- **Targets** (`medialake_node_core/targets.py`). `resolve_targets(config, data, assets)`
  (`targets.py:204`) reads `items`, `scope`, `purposes` and `representation_ids` and returns
  `Target(asset_id, representation_ids)` rows, de-duplicated on `(asset_id, representation_id)`.
  With scope `representations`, for each item the first that applies: the node's `representation_ids`; the node's `purposes`; the item's `representation_id`; the item's `purposes`; the node's built-in default (the `default_purposes` argument, `source/original` for the tier, download and retrieval nodes). A setting the author typed beats what an item carries; an item beats a default. The
  built-in default is code, not a manifest default, so it cannot pass for an author's setting.
  `to_items` (`targets.py:338`) is the one output form, `{asset_id, representation_id?, purposes?}`,
  so nodes chain without a transform step. An `items` setting that is not given reads the upstream
  payload (a non-empty `params.batch.produced`, then an upstream `items` that is present and not
  `None`, in any form, then a non-empty `representations`, then the run's subject asset). An
  upstream `items` that is present (even empty or unreadable) stops with no targets and never
  reaches the subject asset. A `params.batch.produced` that is present decides alone: a
  non-empty list is the answer, anything else (empty, `None`, an object, text) and a
  `params.batch` that is not an object are nothing to act on. An
  `items` setting that is given but empty means nothing to act on: no node falls back to the run's
  own asset then. `scope: representations` that picks nothing raises
  (`TargetResolutionError`), and is never read as "all".
- **Tenant limits** (`medialake_node_core/tenant_settings.py`). `read_pipeline_limits`
  (`tenant_settings.py:58`) reads `GET /tenants/{tenantId}/settings` as the service, with no cache and
  no default; a missing or unreadable limit fails the step. The two limits are
  `pipelineMaxItemsPerStateChange` (1 to 500, default 100) and `pipelineMaxNotificationRecipients`
  (1 to 200, default 50); see the [tenants API](../domains/tenants/api.md). `set-asset-state` and
  `add-asset-comment` use the first as a cap on items, `send-notification` the second as a cap on
  recipients. A node's own `max_items` or `max_recipients` can only lower the tenant value. Over the
  cap, the step fails before it changes anything.
- **Run context** (`context.py:221-222`). `NodeContext` carries `pipeline_name` (never empty in a
  real run) and `triggered_by` (the user id of the person who started the run; empty for an event,
  a schedule or a parent pipeline). `add-asset-comment` uses the name as the author label
  "Pipeline: <name>", and `send-notification` uses `triggered_by` for its run-starter option.
- **Retry keys.** The comment key, the notification key and the tier-move key are hashes of the
  execution id, the step instance id and the target (and the Map iteration), so a retry repeats the
  same call and each Map iteration acts once. See [assets](../domains/assets/segments.md#comments)
  and [notifications](../domains/notifications/delivery.md#sending-to-a-member).
- **Boolean settings are read strictly.** The text `"false"` is false, and a value that cannot be
  read as a boolean fails the step; it is not treated as true.
- **Risk.** These nodes call the Assets, Search, Notifications, Entities and Indexes services as
  the `pipeline-node` service identity, not as the person who started the run (except
  `request-download`). `search-assets` therefore reads the whole tenant, `set-asset-state` can trash
  assets and delete representation files for good, and a comment or notification is written as the
  pipeline. Whoever may create or edit a pipeline can use these nodes at that reach. The tenant
  limits, `dry_run`, hold and archive refusals and the `source/original` guard bound a run; per-user
  run-as for these routes is not built.

## Failure evidence, classification and step reuse

- **Every failure leaves evidence.** Failures before the handler (secrets, subject, references,
  input reads, chunk input) write `error.json` and a failed `NodeRunCompleted` like a handler
  failure. A dependency blip under resolution keeps its retryable class.
- **`error.json`** is exactly `{class, message, context, classified}`. Neither runtime publishes
  **`NodeExecutionCompleted`**.
- **Classification** is table-driven from `contracts/errors/error-classes.json` v2. `KeyError` /
  `TypeError` / `AttributeError` → `NodePermanentError` (`classified: false`); HTTP 400/422
  permanent, 408 timeout; `JSONDecodeError` retried. `raise_for_status` / `raiseForStatus` helpers.
- **Inputs:** only a missing object is "absent"; AccessDenied or throttling on `input.json` or an
  upstream `output.json` fails the run, classified.
- **Logging/metrics:** every Python log line in a run (including a handler's module logger) carries
  the run identity as JSON (`medialake_node_core.log_context`); `service` is the node id; one
  `event=node_run_failed` ERROR line per failure; `NodeFailureCount {NodeId, ErrorClass}`.
- **JS parity:** declared-subject resolution, `{{subject.*}}` / `{{assets.*}}`, `{{secrets.*}}`,
  `ctx.credentials`, `ctx.external_http` (SSRF-safe), redaction on every sink, a timeout guard
  (when it fires, `ctx.signal` aborts and the handler's later `ctx.s3` writes are refused with
  `HandlerAbandonedError`, since JS cannot stop a running handler),
  and step replay (golden keys in `contracts/replay/step-identity-vectors.json`, asserted by both
  runtimes). Integration bindings deploy to Node.js Lambda nodes.
- **Lineage:** both runtimes publish `consumed` in the projector's shape, and `NodeRunCompleted`
  records the resolved subject's representation.
- **Map processors** must be Python (deploy check + lint gate G18).
- **Step reuse works in deployed pipelines.** The compiler gives each Lambda Task whose pinned
  catalog version has `allow_reuse` (manifest `deterministic: true`) and a code digest a `replay`
  block; node Lambdas get `EXECUTIONS_TABLE` and a tenant-scoped GetItem/UpdateItem grant on the
  `REPLAY#STEP#` pointers. The identity is: resolved config, the digest of every input the step was
  handed, code digest, and a content anchor (an input `asset_checksum`, else the run subject's
  content hash: the resolved representation for a `consumes` node, the subject's original
  otherwise). A hit completes the step by reference without the handler; misses execute and advance
  the pointer. Test runs (`/pipelines/{id}/test`)
  get no replay block. Fail-open causes are logged at WARNING.
- **Reference validation.** `validate_graph` refuses (`PIPE_024`) `{{prev.*}}`, unknown aliases,
  self/downstream references and Map-processor outputs; a reference to a node that is merely not
  upstream is advice (`PIPE_025`, `/pipelines/validate` warnings). Alias format is `PIPE_023`.
- `status="failed"` raises `NodePermanentError` in both runtimes; handlers do not accept the
  single-argument `(ctx)` form; the SIGALRM guard is a `BaseException`.

## Models client idempotency

**The Models client's idempotency key is per node instance** (`_next_idempotency_key` in
`medialake_node_core/models.py`, `nextIdempotencyKey` in `node_middleware/models.ts`). Every
Models Service call a node makes carries `Idempotency-Key: sha256(execution:node_ref:chunk:call#)`,
and the service answers a repeated key with the job it already has. `node_ref` is the node
INSTANCE id (`n_detect_submit`), and the node type only when no instance id is known (an ad-hoc
caller). A key built from the type would let two instances of one node in one pipeline present the
same key for their first call, so the second instance would be handed the first one's job (for
example, music identification receiving the music detection job through two instances of one async
submit node) and its wait would register on a finished job. A Step Functions retry of the
same instance still presents the same keys and rejoins its in-flight job. The Python decorator puts
`instance_id` into the client's `caller_context`, which `_camel_caller_context` does not send (only
`pipelineId`, `nodeId`, `executionId` and `nodeRunId` cross the API); the JS client takes it as a
separate `instanceId` option for the same reason. `tests/test_idempotency_key_parity.py` holds the
two formulas to the same field order and checks both prefer the instance id.

**How a middleware change reaches a deployed pipeline.** The layer
build (`infra/constructs/compute/node_middleware_layer_build.py`) publishes a new layer version and
repoints `/{prefix}/{env}/pipelines/node-middleware-python-layer-arn` (and the `-js-` one). The
Pipelines service stack reads that parameter with `value_for_string_parameter`, so the value is
fixed when the stack deploys, into the deploy worker's `NODE_MIDDLEWARE_PYTHON_LAYER_ARN` and
`NODE_MIDDLEWARE_JS_LAYER_ARN` (`infra/stacks/pipelines_service_stack.py`). The deploy worker
attaches those ARNs when it provisions a pipeline's node functions
(`backend/src/pipelines/workers/deploy_pipeline/handler.py`). A pipeline therefore runs the new
middleware only after the layer build, a Pipelines service stack deploy, and its own redeploy, in
that order.

**Managed-output durability and checked domain events.** The Python Asset accessor keeps pending-tag
cleanup best-effort for existing callers but offers an opt-in strict registration path: a managed
file whose lifecycle-pending tag cannot be cleared raises a retryable error after deterministic
registration, so the retry reaffirms the same representation and tries the clear again. Generic
`EventPublisher.publish`, not only lineage publication, checks `FailedEntryCount` and retries
transport or per-entry rejection before failing (`medialake_node_core/assets.py`,
`medialake_node_core/events.py`). With `EVENT_BUS_ARN` set, the same path publishes to the
EventsV2 bus and reads the per-entry verdict instead: an entry with no `ErrorCode` (including
`DEDUPLICATED`) is accepted.

## Outbound calls and node API keys

**Outbound call recording** (`medialake_node_core/call_recorder.py`, JS middleware likewise).
Every outbound call a node makes through the middleware is recorded, redacted with the same rules
as `resolved-config.json`, and written as the step's `calls.json`; `ctx.http` can call other
AWS services and third parties.

**Node API keys** (`medialake_node_core/secrets.py`, `credentials.py`). Nodes receive integration
secrets without the value entering events or logs (lineage details are redacted before
`publish_lineage`). Secrets are cached per warm container for 15 minutes by default, so a rotated
or revoked key stays usable from a warm container for up to that long;
`NODE_SECRET_CACHE_TTL_SECONDS=0` disables the cache for a node. `NodeRunCompleted` carries the
optional `integrations_used` field.

## Model invocations and the release contract

`NodeRunCompleted` carries an optional `model_invocations` list (`medialake_node_core/events.py`)
carrying per-invocation model/prompt provenance; it is published through the same
`publish_lineage` path as the rest of the event. The extension release contract (`release.yaml`
per version, checked by `scripts/lint-extensions.py --strict`) and
the typed handle contract govern node manifests — see `domain-nodes`.

## Runtimes and error taxonomy

**Four runtimes:** `node-middleware-python`, `node-middleware-js`,
`layers/node-middleware-java` (java21) and `layers/node-middleware-rust` (`provided.al2023` /
`provided.al2`). The runtime registry is `layers/build_config/node_runtimes.py`; the pipelines
provisioner reads the Lambda-path-safe twin `pipelines/domain/runtime_facts.py`
(`test_runtime_facts_parity.py` keeps them equal).

**The error taxonomy is enforced end-to-end.** The six classes in
`medialake_node_core/errors.py` map onto `contracts/errors/error-classes.json` (see
[concept-error-classes](error-classes.md)); the ASL generator emits per-class `Retry` and a `Catch` that names all
six, and the step-DLQ disposition derives from the same class.

**Behavioural notes** (Python layer): `_persist_output` raises
on S3 failure so a node cannot report success without its `output.json`; chunk iterations write
to `chunks/{index}/output.json`; artifacts are content-typed at write time; `metadata.json` does
**not** carry `metered_units` — those travel only on `NodeRunCompleted`. All four runtimes treat
`PutEvents` `FailedEntryCount > 0` as a failed publish. The async-wait completion buffer is read
once per completion; a failed read is retried with backoff and re-raised after the last attempt.

## Related

<!-- openwiki: broken internal link [../contracts/node-run-started.md] file "../contracts/node-run-started.md" does not exist. Fix the href or restore the target, then delete this comment. -->
* relates to [Event contract: NodeRunStarted](../contracts/node-run-started.md)
<!-- openwiki: broken internal link [../contracts/node-run-completed.md] file "../contracts/node-run-completed.md" does not exist. Fix the href or restore the target, then delete this comment. -->
* relates to [Event contract: NodeRunCompleted](../contracts/node-run-completed.md)
<!-- openwiki: broken internal link [../integrations/integration-lineage-events.md] file "../integrations/integration-lineage-events.md" does not exist. Fix the href or restore the target, then delete this comment. -->
* relates to [Integration: Lineage and metadata projection](../integrations/integration-lineage-events.md)

## How to apply — authoring a node (verified shape)

Handler contract, verified against `extensions/nodes/analyze-image/1.0.0/src/handler.py`:

```python
from node_middleware import NodeContext, NodeInput, NodeOutput, NodePermanentError, node_handler

@node_handler          # runs the lifecycle documented above
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = dict(ctx.config)          # manifest config_schema fields, variables resolved
    data = inputs.data or {}           # upstream outputs per manifest `consumes`
    if not config.get("model"):
        raise NodePermanentError("'model' config field is required")
    ...
    return NodeOutput(data={"analysis": result})
```

Layout: `extensions/nodes/<name>/<semver>/` with `node-manifest.json` (20 keys — see the
catalog section), `src/handler.py`, `tests/`. Upstream references in config use
`{{nodes.<alias>.output.<path>}}`; at most two extra layers (imaging/ffmpeg).

## Grounded claims

Material propositions below are Claims: each is anchored to the executing lines in
`openwiki/.claims/` and rechecked by OpenWiki on `--update`, so a change under a cited
range flags the bullet.

- `EventPublisher.publish_lineage` publishes through `_put_entry_checked`, which treats `FailedEntryCount > 0` as a failure; reused completions are published by the middleware through the same checked path.
- `_publish_lineage_event` wraps the publish in `except Exception` and logs at DEBUG.
- `_check_buffered_completion` retries `get_object` with backoff and re-raises after the last attempt; only `NoSuchKey` returns `None`.
- The `metadata.json` dict written per run does not include `metered_units`.
- The Java and Rust middlewares inspect `FailedEntryCount` after publishing.
