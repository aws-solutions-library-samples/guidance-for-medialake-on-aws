# Node Manifest Schema (`node-manifest.json`)

A node's manifest declares its identity, runtime, UI form (`fields`), config contract
(`config_schema`), connections, and IAM. It lives at
`extensions/nodes/{node-id}/{version}/node-manifest.json` and is validated by the Pydantic
`NodeVersionDefinition` model in `backend/src/nodes/domain/models.py`. The seeder catalogs it into
DynamoDB + OpenSearch at deploy time.

> **v1 → v2:** this replaces the v1 `spec: v1.0.0` YAML template. There is **no** `spec` header,
> node ids are kebab-case, and each version gets its own folder.

## Contents

- [Top-level fields](#top-level-fields)
- [Enums](#enums)
- [connections](#connections)
- [dynamic_outputs](#dynamic_outputs)
- [fields (UI form)](#fields-ui-form)
- [config_schema & default_values](#config_schema--default_values)
- [iam_policy](#iam_policy)
- [state (pipeline state)](#state-pipeline-state)
- [Complete examples](#complete-examples)

---

## Top-level fields

| Field                     | Type          | Required | Notes                                                                                          |
| ------------------------- | ------------- | -------- | ---------------------------------------------------------------------------------------------- |
| `node_id`                 | string        | Yes      | Kebab-case, `^[a-z][a-z0-9-]*[a-z0-9]$`. Must match the folder name.                            |
| `version`                 | string        | Yes      | `^\d+\.\d+\.\d+$`. Must match the version folder.                                              |
| `runtime`                 | enum          | Yes      | `python3.13` or `nodejs24.x`.                                                                   |
| `category`                | enum          | Yes      | `NodeCategory` (see below).                                                                     |
| `title`                   | string        | Yes      | Human-readable display name.                                                                    |
| `description`             | string        | Yes      | What the node does (shown in the editor).                                                       |
| `icon`                    | string        | Yes      | Icon key (e.g. `brain`, `image-resize`, `play`, `clock`, `git-branch-plus`).                    |
| `execution_pattern`       | enum          | Yes      | `ExecutionPattern` (see below).                                                                 |
| `compute`                 | object \| absent | Yes, except triggers | Typed sizing, one shape per `execution_pattern` (see below). Absent for `eventbridge`.   |
| `max_retries`             | integer       | No       | `0`–`10`, default `0`.                                                                          |
| `artifact_path`           | string \| null | No      | **Always `null` in source.** Stripped before validation; resolved from SSM at seed time.        |
| `connections`             | object        | Yes      | `inputs`, `outputs`, optional `dynamic_outputs`.                                                |
| `fields`                  | array         | Yes      | UI form field descriptors.                                                                      |
| `config_schema`           | object        | Yes      | JSON Schema `{type: "object", properties: {...}}` validating the resolved config.               |
| `default_values`          | object        | Yes      | Default value per field.                                                                        |
| `iam_policy`              | object        | No       | `{statements: [{effect, actions, resources}]}` merged into the node's execution role.           |
| `migration_from`          | string        | No       | Prior version this replaces (used when bumping a major version).                                |
| `tags`                    | array<string> | No       | Search/discovery tags.                                                                          |
| `state`                   | object        | No       | Pipeline-state scopes the node reads or writes through `ctx.state` (see below).                 |

## Enums

### `NodeCategory` (`category`)

`trigger`, `media_processing`, `content_analysis`, `content_generation`, `data_transformation`,
`review`, `asset_operations`, `flow`.

### `ExecutionPattern` (`execution_pattern`)

| Value          | Use for                                                                                  |
| -------------- | ---------------------------------------------------------------------------------------- |
| `lambda`       | Standard synchronous node run as a Lambda (most media_processing / flow nodes).          |
| `task_token`   | Nodes that pause the pipeline until an external async job completes (`.waitForTaskToken`). |
| `eventbridge`  | Trigger nodes (no Lambda; started by an event / manual / schedule).                      |
| `agentcore`    | AI nodes that invoke the Models Service (e.g. `analyze-text`, `generate-text`).           |
| `ecs_fargate`  | Long/heavy compute (design-stage — verify support before relying on it).                 |

### `compute`

| `execution_pattern` | `compute.type` | Keys |
| --- | --- | --- |
| `lambda`, `task_token`, `human_approval` | `lambda` | `profile` (below), `memory_mb`, `ephemeral_mb`, `timeout_seconds` |
| `ecs_fargate` | `fargate` | `vcpu`, `memory_mb` (a valid Fargate pair), `ephemeral_gb` (21–200), `timeout_seconds` |
| `aws_batch` | `batch` | `vcpu`, `memory_mb`, `gpu: {count, kind}`, `timeout_seconds` |
| `agentcore` | `agentcore` | `timeout_seconds` |
| `eventbridge` | none | — |

The old `lambda_profile`, `memory_mb`, `ephemeral_storage_mb`, `ephemeral_storage_gb` and
`default_timeout_seconds` top-level keys are refused. Lambda profiles
(`shared_utilities/compute_sizing.py` holds the table):

| Profile        | Memory   | Timeout |
| -------------- | -------- | ------- |
| `API`          | 512 MB   | 35 s    |
| `API_PARALLEL` | 1769 MB  | 35 s    |
| `BACKGROUND`   | 1024 MB  | 5 min   |
| `HEAVY`        | 4096 MB  | 15 min  |

Also `LIGHT` (512 MB, 2 min) and the vCPU rungs `VCPU_1` (1,769 MB), `VCPU_2` (3,538 MB),
`VCPU_4` (7,076 MB) and `VCPU_6` (10,240 MB).

## connections

```json
"connections": {
  "inputs":  [ { "name": "input", "types": ["text", "data"], "label": "Input", "description": "...", "required": true, "max_connections": 1 } ],
  "outputs": [ { "name": "analysis", "types": ["data"], "label": "Analysis", "description": "..." },
               { "name": "failure",  "types": ["error"], "label": "Failure",  "description": "..." } ],
  "dynamic_outputs": { ... }   // optional, see below
}
```

Each input/output handle: `name` (handle id used by pipeline edges), `types` (array of connection
types), `label`, `description`, optional `required`, optional `max_connections`.

### Connection types (`types`)

`text`, `data`, `image`, `video`, `audio`, `media`, `s3_uri`, `any`, `error`,
`async_job_handle`, `async_job_result`.

- `error` — reserve for a `failure` output handle so failures can route to a branch.
- `async_job_handle` / `async_job_result` — the contract between an async "submit" node and the
  `wait-for-async-job` node.
- `any` — accepts/produces any type (use sparingly; typed handles give better editor validation).

## dynamic_outputs

For nodes whose output handles are derived from config at design time (e.g. `conditional-branch`
generating one handle per rule):

```json
"dynamic_outputs": {
  "enabled": true,
  "mode": "field_driven",
  "source_field": "branches",
  "output_template": {
    "name_prefix": "branch_",
    "name_from": "id",
    "types": ["any"],
    "label_from": "label"
  },
  "min_outputs": 1,
  "max_outputs": 20,
  "static_outputs": ["default"]
}
```

- `mode: field_driven` — outputs are generated from the array in `source_field`.
- `output_template.name_from` / `label_from` — object keys used to build each handle's name/label.
- `name_prefix` — prepended to the derived name (so branch `id: hd` → handle `branch_hd`).
- `static_outputs` — handles that always exist regardless of config (e.g. `default`).

## fields (UI form)

Each entry describes a form control in the pipeline editor. Common shape:

```json
{ "name": "output_quality", "type": "slider", "label": "Output Quality", "required": false,
  "description": "WebP quality (1-100).", "default_value": 80, "min": 1, "max": 100, "step": 1,
  "supports_variables": false }
```

### `FieldType` (`type`)

Base types: `text`, `textarea`, `number`, `select`, `multiselect`, `checkbox`, `slider`, `color`,
`file`, `json`, `code`, `variable`, `group`, `conditional`, `keyvalue`.

Reference/picker types used by richer nodes:

| Field type                  | Meaning                                                                                              |
| --------------------------- | ---------------------------------------------------------------------------------------------------- |
| `model_reference`           | Model picker (Models Service). Extra keys: `capability` (e.g. `chat`), `allow_direct`, `source`.     |
| `prompt_reference`          | Prompt picker (Prompt Service). Stores `{promptId, alias}`; `source: "prompts-service"`.             |
| `conditional_branch_rules`  | Branch-rule editor for `conditional-branch`.                                                         |
| `keyvalue`                  | Key/value map. With `supports_variables: true` values may use `{{path}}` interpolation.              |

Useful field keys: `required`, `default_value`, `placeholder`, `min`, `max`, `step`,
`supports_variables` (enables `{{...}}` in the value), and `options` / `options_source`
(e.g. `"api:/nodes/field-options?source=connectors"`) for dynamically populated selects.

## config_schema & default_values

`config_schema` is a JSON Schema (`type: "object"`) that validates the **resolved** config at
runtime. Every `fields[].name` should map to a property here, and `required` should list mandatory
fields. `default_values` supplies a default for each field (empty string / `{}` / number as
appropriate).

```json
"config_schema": {
  "type": "object",
  "properties": {
    "source_bucket": { "type": "string", "minLength": 1 },
    "proxy_max_dimension": { "type": "integer", "minimum": 100, "maximum": 4096 }
  },
  "required": ["source_bucket"]
},
"default_values": { "source_bucket": "", "proxy_max_dimension": 1920 }
```

For AI nodes, `model` typically uses a `oneOf` of tagged references (Alias / Provider Model /
convenience string) and `prompt` is `{promptId, alias}` — see the `analyze-text` example.

## iam_policy

Optional. Statements are merged into the node's scoped execution role by the deploy worker
(`backend/src/pipelines/infra/iam_generator.py`). The node role already grants scoped CloudWatch
Logs, X-Ray, `s3:Get*`/`Head*` on `{prefix}-*-nodes/*`, and SQS; add only what your node needs.

```json
"iam_policy": {
  "statements": [
    { "effect": "Allow", "actions": ["mediaconvert:CreateJob"], "resources": ["*"] }
  ]
}
```

Deploy-resolved environment variables available to node Lambdas (injected by the deploy worker;
do **not** hardcode bucket names/ARNs — read these): `ASSET_SERVICE_URL`, `MODELS_SERVICE_URL`,
`CONTENT_BUCKET`, `EVENT_BUS_NAME`, `PIPELINE_DATA_BUCKET`, `DERIVED_BUCKET`,
`MEDIACONVERT_ENDPOINT_URL`, `MEDIACONVERT_EXECUTION_ROLE_ARN`, `MEDIA_ASSETS_BUCKET`,
`PENDING_JOBS_TABLE`. (Most nodes never touch these directly — the middleware wires `ctx.s3`,
`ctx.models`, `ctx.data_bucket`, `ctx.derived_bucket`, `ctx.execution_prefix` for you.)

## state (pipeline state)

Optional. Declares which pipeline-state scopes the node uses through `ctx.state`.
The compiler bakes the block
into the node's context at deploy, so editing a published manifest cannot change a deployed
pipeline; the middleware refuses every scope, slot or write the block does not declare
(`StateAccessDenied`). Keys are snake_case like the rest of the manifest.

```json
"state": {
  "trigger":   { "access": "read" },
  "pipeline":  [ { "slot": "hour", "access": "read_write" },
                 { "slot": "names", "access": "read", "sensitive": false } ],
  "step":      { "access": "read_write", "schema_version": 1, "sensitive": true },
  "execution": { "access": "read_write" }
}
```

- `pipeline` lists **slots**: logical document names (`^[a-z0-9][a-z0-9_-]{0,63}$`). A
  pipeline maps a slot to a document with the node's `state_documents` configuration
  (`{"<slot>": "<name>"}`, default: the slot name); two nodes share a document by mapping
  their slots to the same name.
- `step` is the instance's private carry. Bump `schema_version` when its format changes: a row
  written under another version reads as absent.
- `access` is `read` or `read_write`; `trigger` is always `read`.
- The pipeline must enable every declared scope in `settings.state.scopes` (`PIPE_050`), and a
  node that declares state is never reused by step replay (`PIPE_040` advises when its catalog
  record allows reuse).
- A `pipeline` slot may set `"optional": true` (default `false`) when the node also works
  without that memory. Such a slot never raises `PIPE_050`: in a pipeline without
  `settings.state`, or without the pipeline scope, the compiler leaves it out of the node's
  context. A node whose only state is optional slots then gets no state block, so
  `ctx.state.enabled` is false and the handler must check it before calling
  `ctx.state.pipeline()`. With the scope enabled an optional slot behaves like a required one,
  and a state failure still raises.

---

## Complete examples

### Trigger node (`eventbridge`, no lambda) — `manual-trigger`

```json
{
  "node_id": "manual-trigger",
  "version": "1.0.0",
  "runtime": "python3.13",
  "category": "trigger",
  "title": "Manual Trigger",
  "description": "Starts the pipeline when manually triggered by a user.",
  "icon": "play",
  "execution_pattern": "eventbridge",
  "max_retries": 0,
  "connections": {
    "inputs": [],
    "outputs": [
      { "name": "trigger", "types": ["any"], "label": "Trigger",
        "description": "Emitted when the pipeline is manually triggered" }
    ]
  },
  "fields": [
    { "name": "payload", "type": "json", "label": "Default Payload", "required": false,
      "description": "Optional default JSON payload", "supports_variables": false }
  ],
  "config_schema": { "type": "object", "properties": { "payload": { "type": "object" } }, "required": [] },
  "default_values": { "payload": {} },
  "tags": ["trigger", "manual"]
}
```

### Media processing node (`lambda`, nodejs24.x) — `image-proxy-thumbnail` (abridged)

```json
{
  "node_id": "image-proxy-thumbnail",
  "version": "1.0.0",
  "runtime": "nodejs24.x",
  "category": "media_processing",
  "title": "Generate Proxy & Thumbnail",
  "description": "Generates a proxy (max 1920px) and 300px thumbnail as WebP using Sharp.",
  "icon": "image-resize",
  "execution_pattern": "lambda",
  "compute": { "type": "lambda", "profile": "BACKGROUND", "timeout_seconds": 180 },
  "max_retries": 2,
  "connections": {
    "inputs":  [ { "name": "image", "types": ["image"], "label": "Source Image", "description": "..." } ],
    "outputs": [ { "name": "proxy",     "types": ["image"], "label": "Proxy Image",     "description": "..." },
                 { "name": "thumbnail", "types": ["image"], "label": "Thumbnail Image", "description": "..." },
                 { "name": "failure",   "types": ["error"], "label": "Failure",         "description": "..." } ]
  },
  "fields": [
    { "name": "output_prefix", "type": "text", "label": "Output Prefix", "required": true,
      "placeholder": "assets/{{nodes.trigger.output.asset_id}}/renditions/", "supports_variables": true },
    { "name": "output_quality", "type": "slider", "label": "Output Quality", "required": false,
      "default_value": 80, "min": 1, "max": 100, "step": 1 }
  ],
  "config_schema": {
    "type": "object",
    "properties": {
      "output_prefix":  { "type": "string", "minLength": 1 },
      "output_quality": { "type": "integer", "minimum": 1, "maximum": 100 }
    },
    "required": ["output_prefix"]
  },
  "default_values": { "output_prefix": "", "output_quality": 80 },
  "tags": ["image", "proxy", "thumbnail", "webp"]
}
```

### AI node (`agentcore`) — `analyze-text` (model + prompt references)

```json
{
  "node_id": "analyze-text",
  "version": "1.0.0",
  "runtime": "python3.13",
  "category": "content_analysis",
  "title": "Analyze Text",
  "description": "Analyzes text by invoking a model via the Models Service with a compiled prompt.",
  "icon": "brain",
  "execution_pattern": "agentcore",
  "max_retries": 1,
  "connections": {
    "inputs":  [ { "name": "input", "types": ["text", "data"], "label": "Input", "description": "..." } ],
    "outputs": [ { "name": "analysis", "types": ["data"],  "label": "Analysis", "description": "..." },
                 { "name": "failure",  "types": ["error"], "label": "Failure",  "description": "..." } ]
  },
  "fields": [
    { "name": "model",  "type": "model_reference",  "label": "Model",  "required": true, "capability": "chat", "allow_direct": true, "source": "models-service" },
    { "name": "prompt", "type": "prompt_reference", "label": "Prompt", "required": true, "source": "prompts-service" },
    { "name": "variables", "type": "keyvalue", "label": "Prompt Variables", "required": false, "supports_variables": true }
  ],
  "config_schema": {
    "type": "object",
    "properties": {
      "model": {
        "oneOf": [
          { "type": "object", "title": "Alias", "properties": { "kind": { "const": "alias" }, "aliasId": { "type": "string", "minLength": 1 } }, "required": ["aliasId"], "additionalProperties": false },
          { "type": "object", "title": "Provider Model", "properties": { "kind": { "const": "providerModel" }, "providerId": { "type": "string" }, "providerModelId": { "type": "string" }, "region": { "type": "string" } }, "required": ["providerId", "providerModelId"], "additionalProperties": false },
          { "type": "string", "minLength": 1, "title": "Reference String" }
        ]
      },
      "prompt": { "type": "object", "properties": { "promptId": { "type": "string", "minLength": 1 }, "alias": { "type": "string", "minLength": 1 } }, "required": ["promptId"] },
      "variables": { "type": "object" }
    },
    "required": ["model", "prompt"]
  },
  "default_values": {
    "model": { "kind": "providerModel", "providerId": "bedrock", "providerModelId": "anthropic.claude-3-5-sonnet-20240620-v1:0" },
    "prompt": { "promptId": "", "alias": "production" },
    "variables": {}
  },
  "tags": ["ai", "text", "analysis"]
}
```

### Flow node with dynamic outputs — `conditional-branch` (abridged)

See the top of this file for the `dynamic_outputs` block. The `branches` field is a
`conditional_branch_rules` control; each rule has `{id, label, field, operator, value, value_type}`
with operators `eq, ne, gt, gte, lt, lte, exists, notExists, contains, startsWith, endsWith, in,
regex`. A `default` static output catches unmatched inputs. Each rule `id` (`^[a-z0-9_-]{1,57}$`)
produces an output handle `branch_{id}`.

### Async flow node — `wait-for-async-job` (task_token)

```json
{
  "node_id": "wait-for-async-job",
  "version": "1.0.0",
  "runtime": "python3.13",
  "category": "flow",
  "execution_pattern": "task_token",
  "compute": { "type": "lambda", "profile": "BACKGROUND", "timeout_seconds": 7200 },
  "max_retries": 0,
  "connections": {
    "inputs":  [ { "name": "job_handle", "types": ["async_job_handle"], "label": "Job Handle", "required": true, "description": "Async job handle from an upstream submit node." } ],
    "outputs": [ { "name": "completion_result", "types": ["async_job_result"], "label": "Completion Result", "description": "Resume payload built by the completion router." } ]
  },
  "fields": [
    { "name": "timeout_seconds",   "type": "number",  "default_value": 7200, "min": 60, "max": 86400 },
    { "name": "heartbeat_seconds", "type": "number",  "default_value": 300,  "min": 60, "max": 3600 },
    { "name": "dry_run",           "type": "boolean", "default_value": false }
  ],
  "config_schema": { "type": "object", "properties": { "timeout_seconds": { "type": "integer" }, "heartbeat_seconds": { "type": "integer" }, "dry_run": { "type": "boolean" } }, "required": [] },
  "default_values": { "timeout_seconds": 7200, "heartbeat_seconds": 300, "dry_run": false },
  "tags": ["async", "wait", "task-token"]
}
```
