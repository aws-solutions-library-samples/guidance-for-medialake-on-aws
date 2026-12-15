---
type: Domain Topic
title: Pipeline deployment
description: How the deploy worker turns a definition into a state machine, node functions, roles, trigger
  rules and queues, and how it undeploys, tests and adopts node patches.
status: draft
owners:
- media-platform
sources:
- id: deploy-handler
  title: backend/src/pipelines/workers/deploy_pipeline/handler.py
  resource: ../../../backend/src/pipelines/workers/deploy_pipeline/handler.py
- id: deploy-integration-bindings
  title: backend/src/pipelines/workers/deploy_pipeline/integration_bindings.py
  resource: ../../../backend/src/pipelines/workers/deploy_pipeline/integration_bindings.py
- id: provisioner
  title: backend/src/pipelines/infra/provisioner.py
  resource: ../../../backend/src/pipelines/infra/provisioner.py
- id: sfn-generator
  title: backend/src/pipelines/infra/sfn_generator.py
  resource: ../../../backend/src/pipelines/infra/sfn_generator.py
- id: incremental
  title: backend/src/pipelines/domain/incremental.py
  resource: ../../../backend/src/pipelines/domain/incremental.py
- id: compiler-manifest
  title: backend/src/pipelines/domain/compiler_manifest.py
  resource: ../../../backend/src/pipelines/domain/compiler_manifest.py
- id: resource-manifest
  title: backend/src/pipelines/domain/resource_manifest.py
  resource: ../../../backend/src/pipelines/domain/resource_manifest.py
- id: adopt-node-patch
  title: backend/src/pipelines/workers/adopt_node_patch/handler.py
  resource: ../../../backend/src/pipelines/workers/adopt_node_patch/handler.py
- id: stale-detector
  title: backend/src/pipelines/workers/stale_detector/handler.py
  resource: ../../../backend/src/pipelines/workers/stale_detector/handler.py
- id: test-cleanup
  title: backend/src/pipelines/workers/test_cleanup/handler.py
  resource: ../../../backend/src/pipelines/workers/test_cleanup/handler.py
- id: ecs-dispatcher
  title: backend/src/pipelines/workers/ecs_dispatcher/handler.py
  resource: ../../../backend/src/pipelines/workers/ecs_dispatcher/handler.py
- id: pipelines-stack
  title: infra/stacks/pipelines_service_stack.py
  resource: ../../../infra/stacks/pipelines_service_stack.py
- id: identity-features
  title: layers/shared-utilities/python/shared_utilities/identity_features.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/identity_features.py
- id: web-search-features
  title: layers/shared-utilities/python/shared_utilities/web_search_features.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/web_search_features.py
---

# Pipeline deployment

## Overview

The deploy worker `pipeline-deploy-worker` is the one control plane for every change of a pipeline's AWS
resources. Its event has an `action`: `deploy`, `undeploy` or `test`. An unknown action fails with
`PIPE_DISPATCH`. The API routes invoke it asynchronously after they rotate the pipeline's `version_token`.

## Rules and behaviour

**Optimistic lock.** The worker acquires the pipeline with a conditional status update on the
`version_token`. A stale invocation exits silently, and a lost race surfaces as `PIPE_LOCK_CONFLICT`.

**Deploy flow.** A deploy provisions four tiers in order: IAM, Lambda functions, the state machine, and
triggers.

1. `validate`: resolve every node type through the catalog, refuse retired pins, run the definition checks
   of [validation](validation.md), check trigger patterns, the self-loop rule and the rule quota.
2. `creating_resources`: create or update the pipeline's role, the per-tenant trigger role, the step DLQ
   and the log groups.
3. `processing_nodes`: create or update one Lambda function per Lambda-tier node, in parallel with at most
   `DEPLOY_MAX_WORKERS` (default 10) workers and `DEPLOY_MAX_RETRIES` (default 3) attempts. Container-tier
   nodes get an ECS task definition or a Batch job definition instead.
4. `building_asl`: the generator turns the graph into Amazon States Language.
5. `creating_state_machine`: create or update the state machine, publish a version and move the alias.
6. `creating_event_rules`: create one EventBridge rule per trigger, the pipeline's trigger queue, its
   dead-letter queue, the shared trigger Lambda function and its event-source mapping.
7. `finalizing`: write the version snapshot `PIPELINE#{id}#VERSION#{n}` and the resource manifest, set
   `deployed_version`, and publish `PipelineDeployed`.

Each sub-stage is written to the pipeline row, so `GET /pipelines/{pipelineId}` can report
`current_stage`. A failure records `deployment_error` with `code`, `stage`, `message` and `timestamp`,
appends to `error_history`, sets status `failed` and publishes `PipelineDeploymentFailed`.

**Compilation.** The generator groups nodes into topological waves. A single-node wave becomes the node's
own state. A wave of several nodes becomes a synthetic `Parallel` state named `Wave_{i}`, with
`ResultPath` null so the top-level context survives. A pipeline that contains a `conditional-branch` node
uses a sequential path with `Choice` states instead of waves. Trigger nodes compile to no state. A node's
data never travels through the state machine: each node reads its inputs and writes its output under a
deterministic S3 key, and the state carries only the execution context. The compiled definition may not
exceed 256 KiB.

Failure handling in the compiled definition follows the error classes. See
[step failures](step-failures.md).

**Resource manifest and diff.** The deploy writes a resource manifest that lists every resource the
pipeline owns, with hashes of the graph and of each node's configuration. A redeploy computes the diff
against it, so unchanged nodes are not touched. `GET /pipelines/{pipelineId}` reports `has_changes` from
the same comparison.

**Compute tier of a node.** A node runs on the tier of the version that the pipeline pins.

- The worker reads the pinned version row's `execution_pattern` and lays it over the summary row, because
  the summary row mirrors only the newest version. Sizing (`lambda_profile`, timeout, memory) is read from
  the summary row.
- `compute_resource_diff` replaces a node whose manifest resource is on another tier. It creates the node
  on the desired tier and deletes the old Lambda function, ECS task definition or Batch job definition,
  even when the digest and configuration are unchanged.
- The worker deregisters only task definitions that the pipeline's own resource manifest lists. Its role
  holds `ecs:DeregisterTaskDefinition` on `*` because the action has no resource-level permissions.
- The Nodes stack deploys after the Pipelines stack, so the worker that resolves tiers is current before
  the catalog changes.

**Node patch adoption.** `adopt_node_patch` consumes `NodeCreated` and `NodeUpdated` through a queue. For
each deployed pipeline that uses the node type, it advances the pin when the new version is a patch of the
current pin and lies inside the pin's recorded `version_range`. It advances every instance of that type,
records a version entry with trigger `node_patch`, and redeploys through the same lock and deploy worker as
the redeploy route. A minor or major version is left to a person or a template release. A pipeline opts
out with `auto_adopt_patches: false`. There is no global switch.

**Undeploy.** `undeploy` deletes resources in reverse dependency order: rules and schedules, queues, the
trigger function, the state machine, the vended log group, the node functions, then the roles. Each
deletion is best-effort and ignores a resource that is already gone, so a repeated call succeeds. Failures
are collected in `deletion_errors`, the runtime-resource registry records are removed, and the manifest on
the row is cleared. The final status is `deleted` or `draft`. A partial cleanup logs `PIPE_CLEANUP_PARTIAL`.

**Test runs.** `POST /pipelines/{pipelineId}/test` and a draft test invoke the `test` action. A deployed
pipeline reuses its role and Lambda functions and gets only a fresh state machine, possibly limited to the
subgraph between `start_from` and `stop_at`. A pipeline that is not deployed gets the full provisioning,
and every resource carries the tags `mlake:test=true` and `mlake:ttl`. The deployed row is never changed.
The timeout is 600 seconds unless the request sets it. `test_cleanup` runs every 5 minutes, finds tagged
Lambda functions, state machines and rules whose TTL has elapsed through the Resource Groups Tagging API,
and deletes them. A delete error is logged and the scan continues.

**Stuck deployments.** `stale_detector` runs every 5 minutes. It marks a pipeline in `provisioning` or a
provisioning sub-stage as `failed` with code `PIPE_TIMEOUT` when `updated_at` is older than
`STALE_THRESHOLD_MINUTES` (20).

**Per-pipeline resources.** Names embed the frozen resource slug of the pipeline. The heads
`{prefix}-{env}-pipeline-` (state machine) and `{prefix}-{env}-pipe-` (functions, queues, rules, roles)
are fixed, and the IAM scoping depends on them. The slug is set at first deploy and never follows a
rename.

| Resource | Purpose |
|---|---|
| State machine, version and alias | The compiled pipeline. Executions pin a version ARN. |
| One Lambda function per Lambda-tier node | The node code. |
| Pipeline role `pipe-role-*` | The role the node functions and the state machine use. |
| Tenant trigger role | One role per tenant, shared by the tenant's trigger functions. |
| Trigger queue and its dead-letter queue | Buffer events between the rule and the trigger worker. |
| Trigger function | The shared trigger worker code, built by a CodeBuild project. |
| One EventBridge rule per trigger | Routes matching events into the queue. |
| Step DLQ `...-step-dlq` | Receives one record per terminally failed step. |
| Vended log group of the state machine | Source of the step lifecycle subscription, when `pipelines.sfn_logging_enabled` is `true`. |

**Permissions boundary.** IAM requires `PipelineRuntimePermsBoundary` on every pipeline role. The
provisioner role may create a role, put its boundary and put a role policy on `pipe-role-*` only when
`iam:PermissionsBoundary` equals that boundary, and may attach only `AWSLambdaBasicExecutionRole`. Get,
tag, trust-policy update, detach and delete stay open, and no boundary can be removed. The rule covers the
node role and the tenant trigger role. For an existing role, the worker puts the boundary before any
policy write whenever `PERMISSIONS_BOUNDARY_ARN` is set. The deploy worker always sets it. The boundary
is close to the 6,144-character IAM limit, so a size test renders it at worst-case lengths and fails
above the limit.

The boundary scopes MediaConvert `GetJob` and `CancelJob` to `jobs/*` and `GetQueue` to `queues/*`.
`CreateJob`, `ListJobs`, `DescribeEndpoints`, `ListQueues` and the tag actions stay on `*`. It allows
`s3:DeleteObject` only under `completion-buffer/*` and `pipeline-state/*` of the runtime-data bucket.

**S3 scope of a pipeline role.** The role's general S3 grant covers every bucket except the
platform's own (`NotResource` = `{prefix}-{env}-*-{account7}-*` and the CDK bootstrap bucket), so
connector and customer buckets stay reachable and agent runs, webhook bodies, reports and deployable
code do not. Inside the platform the role reaches three buckets by name, and only its own tenant's
prefixes: `runtime-data` (`executions/{t}/`, `tenants/{t}/`, `audio-models/` read-write;
`completion-buffer/{t}/` read and delete; `pipeline-nodes/` and `pipeline-trigger/` read only),
`derived` (`tenant/{t}/`, `tenants/{t}/` read-write) and `uploads` (`shared/{t}/`, `user/{t}/` read
only). The deploy worker passes the bucket pattern as `PLATFORM_BUCKET_ARN_TEMPLATE`. Without it, a
tenant, `RUNTIME_DATA_BUCKET` or `DERIVED_BUCKET` the provisioner refuses to create the role
(`DEPLOY_003`). The boundary allows the same S3 actions on any non-platform bucket and on those three
buckets by name.

**Concurrent writes to the trigger role.** Hydration deploys several pipelines of one tenant at once, and
they all write the same role. Boundary, trust-policy, tag, attach and inline-policy writes retry
`ConcurrentModificationException` and IAM throttling up to 6 attempts with jittered back-off that starts
at 0.5 s, doubles and is capped at 8 s. Creating or repointing a trigger Lambda on a new role also retries
through IAM propagation and the KMS grant window.

**Integration secrets.** Every deploy, including a no-op one, tags the pipeline role `IntegrationTenantId`
and converges its inline `PipelineIntegrationSecrets` policy on the secret ARNs that the nodes bind. It
deletes the policy when no binding remains. The boundary caps this grant: `GetSecretValue` only on this
deployment's integration secret path, only from Lambda code (`lambda:SourceFunctionArn` present), and only
on a secret whose `tenant_id` tag equals the role's tag. A per-node grant can narrow the boundary and never
widen it.

**Service grants.** The per-pipeline inline policy gets service grants only when the node set needs them.

| Grant | Condition | Statements |
|---|---|---|
| Rekognition | A node type starts with `face-` (`pipeline_needs_rekognition`). An empty or unknown node set gets nothing. | `RekognitionDetection`: `DetectFaces`, `DetectLabels`, `RecognizeCelebrities` on `*`. `RekognitionTransientCollections`: collection actions on `collection/{prefix}-{env}-transient-*`. No pipeline role reads or writes a tenant collection. |
| AgentCore web search | A node type is in `WEB_SEARCH_NODE_TYPES` (`web-search`, `classify-entities-web`), by exact membership. | `AgentCoreWebSearch`: `bedrock-agentcore:InvokeWebSearch` on the AWS-managed tool `web-search.v1`, with no condition. |

The boundary declares the same actions in its own copy of each constant, and tests hold the two copies
equal.

**Container nodes.** `ecs_dispatcher` is the Lambda half of the `ecs_fargate` and `aws_batch` patterns.
Step Functions invokes it with `waitForTaskToken`. It starts the Fargate task or submits the Batch job
with the token in the container environment and returns. The state then waits until the container
redeems the token. It guards against a double dispatch.

**Propagation.** Strict rollover indices converge their live mapping at deploy: the Playback state and
event indices, the agent-cost index and the activity-log index receive `put_mapping`, so fields added to
a template reach indices created earlier.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> initializing
    initializing --> validating
    validating --> creating_resources
    creating_resources --> processing_nodes
    processing_nodes --> building_asl
    building_asl --> creating_state_machine
    creating_state_machine --> creating_event_rules
    creating_event_rules --> finalizing
    finalizing --> deployed
    validating --> failed
    creating_resources --> failed
    processing_nodes --> failed
    building_asl --> failed
    creating_state_machine --> failed
    creating_event_rules --> failed
    deployed --> deleting : undeploy
    deleting --> [*]
```

The diagram shows the deploy chain that `domain/lifecycle.py` defines. Any status may move to `failed` or
`deleting`. The worker marks the whole deploy as `provisioning` while it runs, and `stale_detector` treats
both that status and each sub-stage as in progress.

## Interfaces

| Route | Effect |
|---|---|
| `POST /pipelines/{pipelineId}/deploy` | Acquires the lock and invokes `deploy`. Answers `202` with the new token. |
| `POST /pipelines` with `deploy` true | Creates and deploys. |
| `DELETE /pipelines/{pipelineId}` | Invokes `undeploy`. |
| `POST /pipelines/{pipelineId}/test` | Invokes `test`. |

## Errors

| Code | Cause |
|---|---|
| `PIPE_DISPATCH` | The event has an unknown `action`. |
| `PIPE_LOCK_CONFLICT` | The version token is stale or the status does not allow the action. |
| `PIPE_TIMEOUT` | The deployment stayed in a provisioning status too long. |
| `PIPE_PROVISION_GENERIC`, `PIPE_PROVISION_ARTIFACT_MISSING` | Provisioning failed, or a node artifact is missing. |
| `PIPE_COMPILER_MANIFEST`, `PIPE_VERSION_SNAPSHOT` | The compiler manifest or the version snapshot could not be written. |
| `PIPE_ECS_UNCONFIGURED` | A container-tier node has no ECS configuration in this deployment. |
| `PIPE_RULE_QUOTA` | The event bus would exceed its rule quota. |
| `PIPE_CLEANUP_PARTIAL` | Logged when an undeploy could not delete some resources. |
| `PIPE_TEST_EMPTY_GRAPH`, `PIPE_TEST_MISSING_LAMBDA` | A test run has no nodes to run, or a function is missing. |

## Limits

| Limit | Value |
|---|---|
| Compiled definition | 256 KiB |
| Deploy workers per deploy | Default 10 (`DEPLOY_MAX_WORKERS`) |
| Attempts per node function | 3 |

## Related

- [Authoring](authoring.md)
- [Validation](validation.md)
- [Triggers](triggers.md)
- [Step failures](step-failures.md)
- [Architecture](architecture.md)
