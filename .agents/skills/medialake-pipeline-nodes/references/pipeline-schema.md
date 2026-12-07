# Pipeline Schema (v2)

A pipeline is a `PipelineConfiguration` — a ReactFlow-style node graph plus settings and variables.
It is authored in the pipeline editor / Pipelines API, stored on the pipeline row in DynamoDB (the
`configuration` is persisted as a JSON string), and compiled into an AWS Step Functions state
machine at deploy time.

Authoritative model: `backend/src/pipelines/domain/models.py` (`PipelineConfiguration` and friends).

> **v1 → v2:** there are no static `pipeline_library/*.json` files that CDK auto-deploys. Pipelines
> are created/edited through the Pipelines service and deployed by the deploy worker. The graph is
> still node/edge based, but the field names and identity model differ.

## Contents

- [PipelineConfiguration](#pipelineconfiguration)
- [NodeConfig](#nodeconfig)
- [EdgeConfig](#edgeconfig)
- [Settings, variables, triggers](#settings-variables-triggers)
- [Edge wiring rules](#edge-wiring-rules)
- [Variable namespaces](#variable-namespaces)
- [Deployment (deploy worker + SFN generation)](#deployment-deploy-worker--sfn-generation)
- [Example](#example)

---

## PipelineConfiguration

```
PipelineConfiguration:
  nodes:    list[NodeConfig]
  edges:    list[EdgeConfig]
  settings: PipelineSettings
  variables: VariablesConfig | None
```

The pipeline row also carries deployment state managed by the system (not authored by hand):
`state_machine_arn`, `lambda_arns`, `version_token`, `resource_manifest`, `deployment_error`,
`error_history`.

## NodeConfig

| Field               | Type                   | Notes                                                                       |
| ------------------- | ---------------------- | --------------------------------------------------------------------------- |
| `instance_id`       | string                 | `n_{8-char-hex}` — unique within the pipeline, **immutable**.               |
| `node_type`         | string                 | The cataloged `node_id` (kebab-case), **immutable**.                        |
| `alias`             | string                 | Auto-generated, user-editable, ≤ 32 chars. Used in SFN state names.         |
| `category`          | `NodeCategory`         | Must match the node's category.                                             |
| `execution_pattern` | `ExecutionPattern`     | Must match the node's execution pattern (drives which SFN state is emitted). |
| `position`          | object                 | `{x, y}` editor coordinates.                                                |
| `configuration`     | object                 | The node's config values (validated against the node's `config_schema`).    |
| `retry_policy`      | `RetryPolicy` \| null  | Overrides default retries (see below).                                      |
| `version`           | string \| null         | Pinned node version; resolves to latest when null.                          |

`RetryPolicy`: `max_attempts` (3), `backoff_rate` (2.0), `interval_seconds` (2),
`timeout_seconds` (300), `retryable_errors` (`["States.TaskFailed"]`).

## EdgeConfig

| Field           | Type    | Notes                                                       |
| --------------- | ------- | ----------------------------------------------------------- |
| `id`            | string  | Unique edge id.                                             |
| `source`        | string  | Source node `instance_id`.                                  |
| `source_handle` | string  | An **output** handle name on the source node.               |
| `target`        | string  | Target node `instance_id`.                                  |
| `target_handle` | string  | An **input** handle name on the target node.                |
| `data_type`     | string  | Connection type flowing on this edge (`video`, `data`, `any`, ...). |
| `is_primary`    | boolean | Marks the primary path (default `false`).                   |

## Settings, variables, triggers

`PipelineSettings` — each takes effect on the next deploy:
- `retry_attempts` (3, 0–5): `MaxAttempts` of a step's fallback retrier (`States.TaskFailed`)
  when the step has no retry policy of its own; classified errors keep their taxonomy budget.
- `timeout` (unset = no deadline, ≤ 1 year): the run deadline, compiled to the state machine's
  top-level `TimeoutSeconds`. Raised to the longest limit any one step declares; a human
  approval without an SLA or a wait-until-timestamp step removes it.
- `max_concurrent_executions` (40, 1–1000): runs in flight at once — the trigger Lambda's count
  and the trigger queue's event source mapping `MaximumConcurrency` (min 2). A trigger node's
  own positive `max_concurrent_executions` can only lower it.
- `autoStart` is accepted only as `false` (published template bodies carry it) and is not stored.

`VariablesConfig`: `definitions` (list of `VariableDefinition{name, type, default, validations}`)
and `environments` (per-environment override maps). `VariableValidations` supports `min`, `max`,
`enum`, `pattern`.

`TriggerConfig` (for event-driven triggers): `trigger_type` (`eventbridge` / `schedule`),
`event_pattern`, `schedule_expression`, `max_concurrent_executions` (the node's own cap, or
none; it can only lower the pipeline's).

## Edge wiring rules

1. `source_handle` must be a declared **output** `name` on the source node's manifest (or a
   dynamically-generated handle, e.g. `branch_{id}` / `default` for `conditional-branch`).
2. `target_handle` must be a declared **input** `name` on the target node's manifest.
3. `data_type` must be compatible with both the source output types and the target input types.
   A target input typed `any` accepts anything; otherwise the types must intersect.
4. Trigger nodes have no inputs; they connect out via their single `trigger` output.
5. Async flows: a submit node's `async_job_handle` output feeds `wait-for-async-job`'s `job_handle`
   input; the wait node's `completion_result` (`async_job_result`) feeds downstream nodes.

## Variable namespaces

Config values that opt into `supports_variables` may reference other data with `{{namespace.path}}`.
The resolver (`backend/src/pipelines/domain/variable_resolver.py`) supports 8 namespaces:

| Namespace  | Resolves to                                                       |
| ---------- | ---------------------------------------------------------------- |
| `nodes`    | Output of a named node instance, e.g. `{{nodes.trigger.output.asset_id}}`. |
| `prev`     | **Refused** (`VAR_003`): it named an upstream by edge order. Use `nodes.<alias>`. |
| `vars`     | Pipeline variables (4-layer: runtime > pipeline-env > workspace-env > default). |
| `env`      | Environment values.                                              |
| `params`   | Execution/trigger parameters.                                    |
| `ctx`      | Execution context (tenant, ids, ...).                            |
| `assets`   | Asset data.                                                      |
| `prompts`  | **Refused** (`VAR_006`): reference prompts from the node's `prompt` block. |

Resolution is single-pass regex (no recursion), bounded to depth 50. Errors surface as
`VAR_001`–`VAR_006`. At run time the middleware resolves `nodes`, `subject`, `assets` and
`secrets`; an unresolved reference fails the run. Aliases must match `[a-z0-9_]{1,32}`
(`PIPE_023`).

## Deployment (deploy worker + SFN generation)

Deployment is performed by `backend/src/pipelines/workers/deploy_pipeline/handler.py`, in tiers:

1. **Tier 1 — IAM**: build scoped node + SFN roles (`infra/iam_generator.py`). Node role gets scoped
   Logs (`/aws/lambda/{prefix}-{env}-pipe-{pid}-{alias}`), X-Ray, `s3:Get*`/`Head*` on
   `{prefix}-*-nodes/*`, SQS. SFN role gets scoped `lambda:InvokeFunction` on
   `{prefix}-{env}-pipe-{pid}-*` and `events:PutEvents`. A permissions boundary is always attached.
2. **Tier 2 — Lambdas**: provision each node as a per-pipeline Lambda (in parallel), injecting the
   node service env vars (see node-manifest-schema.md § iam_policy). Artifacts are preflighted with
   an S3 `HeadObject`.
3. **Tier 3 — State machine**: generate the ASL (`infra/sfn_generator.py`) and create the state
   machine, then event rules for triggers.

### SFN generation notes (`infra/sfn_generator.py`)

- Trigger nodes are filtered out of the state graph (they start executions, not run as states).
- `_state_kind` keys on `execution_pattern` + `node_type` to emit the right state: task_token wait,
  choice/condition lambda, human approval, or a plain task.
- Each task state passes the slim payload:
  `{ payload_uri.$: "$.nodes.{source}.output_uri", context: { pipeline_id.$: "$$.StateMachine.Name",
  execution_id.$: "$$.Execution.Name", tenant_id.$: "$.context.tenant_id", node_id, instance_id,
  version, config, retry_attempt.$: "$$.State.RetryCount", data_bucket.$, derived_bucket.$,
  execution_prefix.$ } }`.
- `ResultSelector` captures `{payload_uri, status, output_uri}` (+ `routed_to` when the node set a
  `routing_key`). A `Catch` on `[NodeTimeout, NodeExecutionError]` routes to a per-node error state.
- Payloads honor the Step Functions 256 KB limit — hence the S3 payload protocol.
- Non-retryable errors: `CircuitBreakerOpen`, `States.Timeout`, `ValidationError`.

## Example

A minimal image pipeline: manual trigger → generate proxy/thumbnail → register representation.

```json
{
  "nodes": [
    { "instance_id": "n_00000001", "node_type": "manual-trigger", "alias": "start",
      "category": "trigger", "execution_pattern": "eventbridge",
      "position": { "x": 320, "y": 200 }, "configuration": {} },

    { "instance_id": "n_00000002", "node_type": "image-proxy-thumbnail", "alias": "renditions",
      "category": "media_processing", "execution_pattern": "lambda", "version": "1.0.0",
      "position": { "x": 620, "y": 200 },
      "configuration": {
        "output_prefix": "assets/{{nodes.start.output.asset_id}}/renditions/",
        "output_quality": 80
      } },

    { "instance_id": "n_00000003", "node_type": "representation-register", "alias": "register",
      "category": "asset_operations", "execution_pattern": "lambda",
      "position": { "x": 920, "y": 200 }, "configuration": {} }
  ],
  "edges": [
    { "id": "e1", "source": "n_00000001", "source_handle": "trigger",
      "target": "n_00000002", "target_handle": "image", "data_type": "image", "is_primary": true },
    { "id": "e2", "source": "n_00000002", "source_handle": "proxy",
      "target": "n_00000003", "target_handle": "input", "data_type": "image", "is_primary": true }
  ],
  "settings": { "retry_attempts": 3, "timeout": 3600, "max_concurrent_executions": 40 }
}
```

Validation before deploy:

- Every `node_type` exists in the node catalog (seeded from `extensions/nodes`).
- Each edge's `source_handle`/`target_handle` exist on the respective node manifests and
  `data_type` is compatible.
- `configuration` for each node validates against that node's `config_schema`.
- `{{...}}` references use a valid namespace and resolvable path.
