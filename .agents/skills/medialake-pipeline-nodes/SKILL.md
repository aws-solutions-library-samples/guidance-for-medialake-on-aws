---
name: medialake-pipeline-nodes
description: >
  Create, develop, and test MediaLake v2 pipeline nodes and pipelines. Use when asked to
  add a new pipeline node, write a node-manifest.json, implement a Python or TypeScript node
  handler, write node tests, register a node in the build manifest, create or edit a pipeline
  configuration, or modify existing nodes/pipelines. Triggers on: node, pipeline, node manifest,
  node handler, node middleware, NodeContext, Models Service, Step Functions, execution pattern,
  trigger node, flow node, conditional branch, async job, proxy, thumbnail, embedding, extension node.
---

# MediaLake v2 — Pipeline Nodes & Pipelines

> **Applies to: MediaLake v2** (this repo — `backend/`, `frontend/`, `infra/`, `layers/`, `extensions/`).
> The v1 architecture (`lambdas/nodes/`, `s3_bucket_assets/pipeline_nodes/`, `medialake_stacks/`,
> `pipeline_library/`) is **completely different** — do not apply v1 patterns here. If you are in
> the v1 repo, use the v1 skill instead.

## What changed from v1 (read this first)

| Concept              | v1                                                         | **v2 (this repo)**                                                                 |
| -------------------- | ---------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| Node definition      | `spec: v1.0.0` **YAML** template in `s3_bucket_assets/...` | **`node-manifest.json`** (JSON Schema-based) in `extensions/nodes/{id}/{version}/` |
| Node id style        | `snake_case`                                               | **`kebab-case`** (`^[a-z][a-z0-9-]*[a-z0-9]$`)                                      |
| Node versioning      | single folder per node                                     | **explicit semver folder** `{id}/{version}/`                                       |
| Runtimes             | Python only                                                | **`python3.13` and `nodejs24.x`** (multi-runtime)                                  |
| Handler entrypoint   | `index.py` → `lambda_handler(event, context)`             | `src/handler.py` → `@node_handler def execute(ctx, inputs)` **or** `src/handler.ts` |
| Middleware           | `lambda_middleware` decorator (common_libraries)           | **`node_middleware` layer** — `NodeContext` / `NodeInput` / `NodeOutput`           |
| Node "types"         | `utility / integration / trigger / flow`                   | **`category` + `execution_pattern`** (see taxonomy below)                          |
| AI / model calls     | direct `boto3` bedrock calls in-node                       | **Models Service** via `ctx.models` — **no provider SDK in the node**              |
| Registration         | CDK `LambdaDeployment` in `nodes_stack.py`                 | **seed-time**: add to `extensions/nodes/pipeline-node-manifest.json`, seeder catalogs it |
| Pipeline definition  | JSON in `pipeline_library/`                                | ReactFlow `PipelineConfiguration` stored via the Pipelines API/DynamoDB           |
| Data between nodes   | `payload.data` / `payload.assets` wrapped by middleware    | **S3 payload protocol** — `input.json` / `output.json` under an execution prefix   |
| Tests                | mock deps via `sys.modules` before import                  | **real layer on `sys.path`** (conftest), call `execute.__wrapped__(...)`           |

## When to use

- Creating a **new pipeline node** in `extensions/nodes/{node-id}/{version}/`
- Writing or editing a **`node-manifest.json`**
- Implementing a **Python** (`src/handler.py`) or **TypeScript** (`src/handler.ts`) node handler
- Writing **unit tests** for a node (`tests/test_handler.py` + `conftest.py`)
- Registering a node in **`extensions/nodes/pipeline-node-manifest.json`**
- Creating or editing a **pipeline configuration** (ReactFlow nodes/edges + variables)
- Modifying node middleware behaviour in `layers/node-middleware-python` / `layers/node-middleware-js`

## When NOT to use

- General CDK/infra changes unrelated to nodes/pipelines (use `infra/` stacks directly)
- Frontend pipeline-editor UI changes (`frontend/src/features/pipelines`)
- Other backend domain services (assets, search, models, prompts) unless a node calls them
- Authoring Models Service or Prompt Service logic (nodes only *reference* them)

## Inputs required before starting a node

- **Node purpose** — what it does (e.g. "resize image to proxy + thumbnail", "summarize text")
- **Category** — one of: `trigger`, `media_processing`, `content_analysis`, `content_generation`,
  `data_transformation`, `review`, `asset_operations`, `flow`
- **Execution pattern** — `lambda`, `task_token`, `eventbridge`, `agentcore`, or `ecs_fargate`
- **Runtime** — `python3.13` or `nodejs24.x`
- **Connections** — input/output handle names and their connection types
- **Downstream services** — does it call the Models Service (`ctx.models`), Asset Service, S3, etc.?

## Key directories

| Purpose                          | Path                                                                 |
| -------------------------------- | -------------------------------------------------------------------- |
| Node source (per version)        | `extensions/nodes/{node-id}/{version}/`                              |
| Node manifest                    | `extensions/nodes/{node-id}/{version}/node-manifest.json`           |
| Node handler                     | `.../src/handler.py` (python3.13) or `.../src/handler.ts` (nodejs24.x) |
| Node tests + harness             | `.../tests/test_handler.py`, `.../conftest.py`                      |
| Build/registration manifest      | `extensions/nodes/pipeline-node-manifest.json`                      |
| Python node middleware layer     | `layers/node-middleware-python/python/node_middleware/`             |
| JS/TS node middleware layer       | `layers/node-middleware-js/nodejs/node_middleware/`                 |
| Nodes backend service            | `backend/src/nodes/` (api, domain, infra, workers/seed_catalog)     |
| Node domain model (validation)   | `backend/src/nodes/domain/models.py` (`NodeVersionDefinition`)      |
| Pipelines backend service        | `backend/src/pipelines/` (api, domain, infra, workers)              |
| Pipeline config model            | `backend/src/pipelines/domain/models.py` (`PipelineConfiguration`)  |
| Pipeline → Step Functions ASL    | `backend/src/pipelines/infra/sfn_generator.py`                      |
| Pipeline deploy worker           | `backend/src/pipelines/workers/deploy_pipeline/handler.py`          |
| Verified behaviour (authoritative) | `openwiki/concepts/node-middleware.md`, `openwiki/domains/nodes/concept.md`, `openwiki/domains/pipelines/concept.md` |

## Workflow

### A. Create a new node

1. **Pick id, version, runtime, category, execution pattern.** Node id is kebab-case; create the
   folder `extensions/nodes/{node-id}/{version}/` (e.g. `my-node/1.0.0/`).

2. **Write `node-manifest.json`.** Read [references/node-manifest-schema.md](references/node-manifest-schema.md)
   for the full field reference, enums, connection types, `fields`/`config_schema` and
   `dynamic_outputs`. Set `artifact_path` to `null` (it is resolved at seed time).

3. **Implement the handler.** Read [references/node-development-patterns.md](references/node-development-patterns.md)
   for the Python `@node_handler` pattern, the TypeScript `nodeHandler` pattern, the `NodeContext`
   contract, the S3 payload protocol, the async (`task_token`) pattern, and the Models Service
   (`ctx.models`) contract for AI nodes.

4. **Register the node** in `extensions/nodes/pipeline-node-manifest.json` — add
   `{node_id, version, runtime, source_path}`. Without this entry the node is not built/deployed.

5. **Write tests** in `tests/test_handler.py` with a `conftest.py` that puts `src/` and the
   middleware layer on `sys.path`. See [references/node-development-patterns.md](references/node-development-patterns.md) § Testing.

6. **Run tests**: `python -m pytest extensions/nodes/{node-id}/{version}/tests/ -v`

### B. Create or edit a pipeline

1. Read [references/pipeline-schema.md](references/pipeline-schema.md) for the `PipelineConfiguration`
   shape (`nodes`, `edges`, `settings`, `variables`), instance ids, edge handle rules, and the
   variable namespaces.
2. Each pipeline node references a real `node_id` (+ `version`) that exists in the node catalog.
3. Wire edges: `source_handle` must be a real **output** name on the source node; `target_handle`
   must be a real **input** name on the target; connection **types** must be compatible.

### C. Modify an existing node

1. Read the existing `node-manifest.json` and handler.
2. **Breaking changes** (inputs/outputs/config shape) → bump to a new version folder
   (`{id}/2.0.0/`) and use `migration_from` rather than editing in place.
3. Update the manifest, handler, and tests together; keep `config_schema` and `default_values` in sync.

## Quick validation checklist

### Node manifest

- [ ] Folder is `extensions/nodes/{node-id}/{version}/`; `node_id` matches folder and is kebab-case
- [ ] `version` matches the folder name and is `MAJOR.MINOR.PATCH`
- [ ] `runtime` is `python3.13` or `nodejs24.x`
- [ ] `category` is a valid `NodeCategory`; `execution_pattern` is a valid `ExecutionPattern`
- [ ] `lambda_profile` is set for `lambda` nodes (`API`/`API_PARALLEL`/`BACKGROUND`/`HEAVY`) and `null` for triggers
- [ ] `artifact_path` is `null` (resolved at seed time — never hardcode an S3 key)
- [ ] `config_schema` is `{ "type": "object", "properties": {...} }`; every `fields[].name` has a matching schema property
- [ ] `default_values` covers every non-required field; connection `types` use valid type names
- [ ] `error`-typed output handle present if the node can fail into a routed branch

### Handler

- [ ] Python: `from node_middleware import ...` and `@node_handler def execute(ctx, inputs) -> NodeOutput`
- [ ] TypeScript: `export const handler = nodeHandler(async (ctx, inputs) => ...)` from `layers/node-middleware-js`
- [ ] Handler never builds S3 keys by hand — uses `ctx.execution_prefix` / `ctx.save_artifact()` / `ctx.get_artifact_uri()`
- [ ] AI/model nodes call **`ctx.models`** (invoke/embed/generate_image) — **no `boto3`/bedrock SDK in the node**
- [ ] Prompts referenced by **`promptId` + `alias`**, never by name
- [ ] Async nodes use the `task_token` pattern (see `wait-for-async-job`), not in-Lambda polling

### Registration & tests

- [ ] Node added to `extensions/nodes/pipeline-node-manifest.json`
- [ ] `conftest.py` prepends `src/` and `layers/node-middleware-python/python` to `sys.path`
- [ ] Tests call `execute.__wrapped__(ctx, NodeInput(...))` and inject fakes via `ctx.models` etc.
- [ ] AI nodes include a test asserting no provider SDK in handler source
- [ ] `python -m pytest extensions/nodes/{id}/{version}/tests/ -v` passes

### Pipeline

- [ ] Every node references a cataloged `node_id` + `version`
- [ ] `source_handle` exists in the source node's outputs; `target_handle` exists in the target's inputs
- [ ] Connection types are compatible across each edge
- [ ] Variables use `nodes`, `vars`, `env`, `params`, `ctx`, `assets`, `subject` or `secrets` with `{{path}}` (`prev` and `prompts` are refused); aliases match `[a-z0-9_]{1,32}`

## Files in this skill

| File                                                                       | When to read                                                                                                             |
| -------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| [references/node-manifest-schema.md](references/node-manifest-schema.md)   | Writing/editing `node-manifest.json`: all fields, enums, connection types, `fields`/`config_schema`, `dynamic_outputs`. |
| [references/node-development-patterns.md](references/node-development-patterns.md) | Handlers (Python + TS), the `NodeContext`/`NodeInput`/`NodeOutput` contract, S3 payload protocol, async/task-token, Models Service, registration, testing. |
| [references/pipeline-schema.md](references/pipeline-schema.md)             | Pipeline `PipelineConfiguration`, node/edge schema, deployment (deploy worker + SFN generation), variable namespaces.   |

## Status caveats (verify before relying on these)

The knowledge bundle, not this skill, says what is shipped: read `openwiki/concepts/node-middleware.md`
(lifecycle, errors, manifests, variables, lineage and provenance contributions) and the nodes and
pipelines domain concepts before relying on a capability, and confirm in
`layers/node-middleware-*/` when in doubt. Historical design intent (for example the ECS Fargate
node contract) is kept by the maintainers as a design record; it is not a statement of what runs today.
