# Authoring a node version

Read [`extensions/README.md`](../README.md) first for the contract every artifact
follows. This page is what is specific to nodes.

## Files

```
extensions/nodes/<node_id>/
  README.md                  # what it is (H1 == manifest title)
  <version>/
    node-manifest.json       # strict: backend/src/nodes/domain/models.py NodeVersionDefinition
    release.yaml
    src/                     # handler + tests (or the version dir itself for compiled languages)
    presets/*.json           # optional system presets
```

## `node-manifest.json`

The keys, and where each one ends up:

| Key | Purpose |
|---|---|
| `node_id`, `version` | must equal the directory names (G5) |
| `runtime`, `category`, `title`, `description`, `icon`, `execution_pattern` | catalog identity; `description` ≤ 200 chars — the palette hover card |
| `connections.inputs[] / outputs[]` | the handles; what `{{nodes.<alias>.output.<name>}}` addresses |
| `parameters[]` | **the one declaration of configuration** (below) |
| `build` | present ⇒ the node has an artifact and is in the build set (below) |
| `consumes`, `produces` | the asset contract |
| `layers`, `compute`, `max_retries` | runtime sizing: `compute` is one typed block per execution pattern (`lambda`: `profile`, `memory_mb`, `ephemeral_mb`, `timeout_seconds`; `fargate`: `vcpu`, `memory_mb`, `ephemeral_gb`, `timeout_seconds`; `batch`: `vcpu`, `memory_mb`, `gpu`, `timeout_seconds`; `agentcore`: `timeout_seconds`); `task_token` and `human_approval` nodes declare `lambda`, triggers declare none |
| `deterministic`, `write_scope`, `map_compatible` | replay / Map eligibility |

Never declare `artifact_path`, `code_package_digest`, `allow_reuse`, `readme_markdown`,
`released_at`, `release_notes`, `change_kind`, `breaking` — the seeder computes or reads
those, and a manifest that declares them is refused.

### `parameters` — declared once

```json
{
  "name": "thumbnail_lossless",
  "type": "boolean",
  "label": "Lossless thumbnail",
  "description": "Encode the thumbnail without generation loss.",
  "input_mode": "config",
  "default": false,
  "face": false
}
```

- `type` is a closed enum: `text`, `textarea`, `number` (+ `integer: true`), `slider`, `boolean`, `select`, `multiselect`, `json`, `array`, `keyvalue`, `group` (with `children`), `code`, `color`, `file`, `variable`, and the reference kinds `model_reference`, `prompt_reference`, `agent_reference`, `integration_reference`, `representation_type`, `canvas_node_reference`, `conditional_branch_rules`.
- `input_mode`: `config` (a form control, the default), `wired` (arrives on the payload via a `{{…}}` reference — no form control), `either`.
- `face: true` renders it as a chip on the node face. Always state it.
- Scalar constraints: `min`, `max`, `exclusive_min`, `step`, `min_length`, `max_length`, `pattern`, `format`, `min_items`, `max_items`, `unique_items`, `nullable`, `options` (+ `options_strict: false` when the options are suggestions), `options_source` (`api:/route` or `dynamic:key`), `depends_on`, `visible_when: {field, equals}` or `{field, in: [values]}` (shown when the sibling is any listed value).
- `value_schema`: a verbatim JSON Schema for the *value* when the type alone is not the whole truth (a reference stored as `{kind, aliasId}`, a `oneOf` ladder). The form still renders by `type`.
- `allow_expression: true` widens the schema with `string` so a `{{…}}` reference validates for a non-string type.

`config_schema` is **generated** from `parameters` at seed time (`shared_utilities.parameters.generate_config_schema`) and stored on the version row. Do not write it. `fields` and `default_values` no longer exist.

### `build` — is there an artifact?

```json
"build": {
  "strategy": "python",        // python | node | rust | java | …  (default: from runtime)
  "architecture": "arm64",     // arm64 | x86_64
  "handler": "handler.handler",
  "source_path": "src",        // relative to THIS version directory
  "packaging": "zip",          // zip | container
  "dockerfile": "Dockerfile"   // container only
}
```

The build set is *every manifest with a `build` block* — `layers/build_config/node_registry.py --emit`
produces what the buildspecs read. A node with no artifact (EventBridge triggers,
AgentCore hand-offs, task-token waits) simply has no `build` block. `execution_pattern`
does not decide this; the block does.

A buildable version whose artifact is missing at seed **fails the seed by name**.
There is no silent skip.

## `release.yaml`

See [`extensions/README.md`](../README.md) (release record). For a node, `change_kind` carries real weight: pipelines
adopt your **patches automatically**, so a patch must be behaviour-preserving — same
inputs, same outputs, same parameter semantics. If an output field is renamed or a
default changes meaning, that is a **minor at least**, and G9 will not let you call
it a fix.

## `README.md`

What the node is for, when to use it, gotchas, migration notes between majors. Do
not list inputs/outputs/parameters — the manifest declares them and the user guide's
node reference renders them next to your README text.

## Data between steps goes through S3

A step's output reaches the next step through S3, never through Step Functions state.
The middleware writes whatever the handler returns to `nodes/{instance_id}/output.json`
and returns only `{payload_uri, status, correlation_id, routed_to?}`; the next step's
middleware reads the upstream `output.json` by inbound edge. The state machine carries
references and control scalars only, which also keeps runs clear of the 256 KB state
limit.

- Return your result from the handler; do not try to pass data in the response.
- For a large result (a page set, a frame list), write it under
  `ctx.s3.node_artifact_uri(ctx.instance_id, name)` or as a run artifact
  (`medialake_node_core.artifact_io`) and return the URI. HTTP Request's `items_uri` is the
  pattern.
- A control decision the state machine makes itself (a join's "did it write output",
  Delay's "wait until") reads S3 and keeps only the one value it needs.

Enforced by `backend/tests/pipelines/infra/test_s3_only_step_io.py` (every compiled shape:
Lambda results select only control keys, payloads read only the run context, every
native task is on an allowlist) and by `test_s3_only_io` in the Python and JS middleware.

## Failing well

A node fails by raising (Python) or throwing (JS); the middleware turns that into `error.json`,
a failed `NodeRunCompleted` and the class-named error Step Functions retries or catches. What
you raise decides whether the step is retried, so:

- Raise a contract class when you know the cause: `NodePermanentError` for bad input,
  `NodeTransientError` / `NodeThrottledError` for a dependency that may recover,
  `NodeCredentialError` for a rejected key.
- For an HTTP response, call `raise_for_status(resp, service="...", action="...")`
  (`await raiseForStatus(...)` in JS) instead of `raise RuntimeError(f"... {status}")`: a 400
  is then permanent, a 429 throttled and a 5xx transient. A bare `RuntimeError` is retried three
  times whatever it meant.
- Returning `NodeOutput(status="failed", error="...")` is the same as raising
  `NodePermanentError("...")`.
- Do not catch the middleware's timeout: in Python it is a `BaseException`, so `except Exception`
  will not swallow it.

The full table is `contracts/errors/error-classes.json`.

## References in config

`{{nodes.<alias>.output.<path>}}` (`items[0]`, `items[-1]` or `items.0` index lists; `?? <default>` stands in for a missing value), `{{subject.*}}`,
`{{assets.<id>.resolve(accepts=...)}}` and `{{secrets.NAME}}` are resolved before the handler
runs. **A reference that does not resolve fails the run** with every miss listed: the handler
never sees a literal `{{...}}`. `{{prev.*}}` is refused. Aliases must match `[a-z0-9_]{1,32}`.

## Runtime support

`python3.13` and `nodejs24.x` nodes get the same middleware: subject resolution, the
references above, `ctx.credentials` / `ctx.external_http`, step replay, timeouts, lineage and
logging. Only Python nodes may set `map_compatible: true` (gate G18): the Map's chunk I/O
exists only in the Python middleware.

## A long model call: submit, wait, collect

A node whose Models Service call can outlast the step (a queued job) uses the same
three-step shape as `analyze-video` and `image-generation` (Asynchronous mode):

```
<node>[submit] → wait-for-async-job → <node>[collect] → …
```

Use `medialake_node_core.models_jobs` for both ends rather than writing them again:
`models_job_handle(submission, metadata=…)` builds the Job Handle output (with
`event_source` and `job_id` at the top, where Wait for Async Job reads them);
`incoming_models_job(inputs.data)` tells the collect instance it has been resumed;
`read_finished_job(ctx.models, handle)` and `read_job_result(ctx.http, job)` read the
finished job and its (possibly offloaded) result. Released versions keep their own
copies of this code; adopt the helper in the next version.

## Walkthrough: `delay 1.0.0 → 1.0.1` (a fix)

1. `cp -r extensions/nodes/delay/1.0.0 extensions/nodes/delay/1.0.1`
2. In `1.0.1/node-manifest.json`, set `"version": "1.0.1"`. Fix the code in `1.0.1/src/`.
3. Write `1.0.1/release.yaml`:
   ```yaml
   api_version: medialake.release/v1
   released_at: 2026-09-20
   change_kind: fix
   supersedes: 1.0.0
   notes: |
     Waits the full duration when `seconds` is a string ("2") rather than treating it as 0.
   ```
4. `make lint-extensions STRICT=1` — G1 parses both files, G2 checks the date is not before 1.0.0's, G9 checks `fix` fits a patch bump.
5. `make gen-docs` — the node reference page gains the 1.0.1 row.
6. `scripts/ci/node-suites.sh delay` (the node's own tests) and `make test-scope`.

On the next deploy the catalog seeds 1.0.1, publishes `NodeCreated`, and every
deployed pipeline pinned at `~1.0.0` adopts it and redeploys. *Learn: First
Pipeline* (the learning pack) is one of them — a good place to watch it happen.

## Walkthrough: `delay 1.0.1 → 1.1.0` (a feature)

Same steps, `change_kind: feature`, version `1.1.0`. Nothing adopts it automatically.
On merge to `main`, CI runs `scripts/bump-node-deps.py` and opens an MR with a
`dependency-bump` release for every template whose range excluded 1.1.0 — a human
merges it. If you changed an output's shape, say so in `notes`; the MR flags your
release as `feature` so the reviewer checks body references.
