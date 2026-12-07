# Node Development Patterns (v2)

How to implement node handlers (Python and TypeScript), use the `node_middleware` contract, call
the Models Service, handle async jobs, register a node, and write tests.

> **v1 → v2:** there is no `lambda_handler(event, context)` and no `lambda_middleware`. Python nodes
> use the `node_middleware` layer with a typed `NodeContext`; data flows via an S3 payload protocol,
> not an in-memory `payload.data` envelope.

## Contents

- [The S3 payload protocol](#the-s3-payload-protocol)
- [Python handler (`@node_handler`)](#python-handler-node_handler)
- [The NodeContext / NodeInput / NodeOutput contract](#the-nodecontext--nodeinput--nodeoutput-contract)
- [TypeScript handler](#typescript-handler)
- [Calling the Models Service (AI nodes)](#calling-the-models-service-ai-nodes)
- [Async jobs (task_token pattern)](#async-jobs-task_token-pattern)
- [Error handling & retries](#error-handling--retries)
- [Registration & build](#registration--build)
- [Testing](#testing)
- [Troubleshooting](#troubleshooting)

---

## The S3 payload protocol

Nodes do **not** pass large payloads through Step Functions. Instead, each node reads and writes
JSON files under a per-execution S3 prefix on the pipeline data bucket:

```
executions/{tenant_id}/{pipeline_id}/{execution_id}/
  nodes/{instance_id}/input.json      # what this node receives
  nodes/{instance_id}/output.json     # what this node produced (the node-IO envelope)
  nodes/{instance_id}/metadata.json   # timing / status / artifact metadata
  nodes/{instance_id}/error.json      # written on failure
  nodes/{instance_id}/artifacts/{name}  # binary/large artifacts
```

The Step Functions state passes only a slim reference. A node receives an event shaped like:

```json
{ "payload_uri": "s3://.../nodes/{upstream_instance}/output.json",
  "context": { "pipeline_id": "...", "execution_id": "...", "tenant_id": "...",
               "node_id": "...", "instance_id": "...", "version": "...",
               "config": { ... }, "retry_attempt": 0,
               "data_bucket": "...", "derived_bucket": "...", "execution_prefix": "executions/.../" } }
```

and returns a slim response:

```json
{ "payload_uri": "s3://.../nodes/{this_instance}/output.json", "status": "completed", "correlation_id": "..." }
```

`output.json` is the **node-IO envelope**: `{ "data": {...}, "source_instance_id": "...", "source_handle": "...", "artifacts": {...} }`.

For Python nodes the `@node_handler` decorator does all of this reading/writing for you — you only
work with `ctx`, `inputs`, and the `NodeOutput` you return. TypeScript nodes currently implement the
protocol inline.

## Python handler (`@node_handler`)

```python
# extensions/nodes/{node-id}/{version}/src/handler.py
from __future__ import annotations

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler


@node_handler
def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """One-line summary of what this node does."""
    config = dict(ctx.config)          # fully-resolved config (secrets already substituted)
    data = inputs.data or {}           # upstream node's `data`

    # ... do work; use ctx.s3, ctx.models, ctx.http, ctx.assets, ctx.events as needed ...
    # persist a binary artifact if needed:
    #   uri = ctx.save_artifact("thumbnail.webp", png_bytes, "image/webp")

    return NodeOutput(data={"result_key": "value"})
```

Rules:

1. The handler function is `execute(ctx, inputs)` and is wrapped with `@node_handler`.
2. Import everything from `node_middleware` (provided by the `node-middleware-python` layer).
3. Return a `NodeOutput`. Do **not** read/write `input.json` / `output.json` yourself — the
   decorator does it. It also enforces the execution-prefix, sets metadata, stamps the correlation
   id, publishes EMF metrics (namespace `MediaLake/Nodes`), and guards the Lambda deadline (raises
   `NodeTimeoutError` 5-30 s before the hard timeout, a margin of 25% of the remaining time).
   The handler signature is always `(ctx, inputs)`.
5. Log through `ctx.logger` or a module `logging.getLogger(__name__)`: both carry the run's
   identity (`node_run_id`, `correlation_id`, ...) as JSON, so the step's log view shows them.
6. Never build S3 keys by hand — use `ctx.execution_prefix`, `ctx.get_artifact_uri(name)`, or
   `ctx.save_artifact(name, data, content_type)`.

### Local import shim

Node handlers include a small fallback so they import cleanly outside Lambda (tests add the layer to
`sys.path` via `conftest.py`, but the shim keeps `python src/handler.py` working too):

```python
try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
except ImportError:  # pragma: no cover
    import sys
    from pathlib import Path
    _LAYER = Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    sys.path.insert(0, str(_LAYER))
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
```

## The NodeContext / NodeInput / NodeOutput contract

Defined in `layers/node-middleware-python/python/node_middleware/context.py`.

### `NodeInput`

| Attr                 | Type              | Notes                                                                       |
| -------------------- | ----------------- | --------------------------------------------------------------------------- |
| `data`               | `dict[str, Any]`  | The upstream node's `data` (from its `output.json`).                        |
| `source_instance_id` | `str`             | Instance id of the upstream node, or `"trigger"`.                           |
| `source_handle`      | `str`             | The upstream output handle that fed this input.                             |
| `artifacts`          | `dict[str, str]`  | Logical artifact name → S3 URI of attachments.                              |

### `NodeOutput`

| Attr          | Type              | Notes                                                                                          |
| ------------- | ----------------- | ---------------------------------------------------------------------------------------------- |
| `data`        | `dict[str, Any]`  | JSON-serialisable payload persisted as `output.json` and forwarded downstream.                 |
| `artifacts`   | `dict[str, Any]`  | `bytes` blobs (middleware uploads under `artifacts/{name}`) or already-uploaded S3 URIs.        |
| `status`      | `str`             | Defaults to `"completed"`. May be `"failed"` / `"skipped"` to short-circuit without raising.   |
| `error`       | `str \| None`     | Human-readable message when `status` is not `"completed"`.                                     |
| `routing_key` | `str \| None`     | Optional control scalar → surfaced as `routed_to` in the slim response. Must match `^[a-z0-9_-]{1,64}$`; invalid values raise a non-retryable error. |

### `NodeContext`

Identity: `pipeline_id`, `execution_id`, `correlation_id`, `tenant_id`, `node_id`, `instance_id`,
`version`, `retry_attempt`, `parent_pipeline_id`, `parent_execution_id`.

Config & storage: `config` (resolved, secrets substituted), `data_bucket`, `derived_bucket`,
`execution_prefix`.

Helpers (wired by the decorator): `ctx.s3` (`S3Helpers`), `ctx.assets` (`AssetAccessor`),
`ctx.models` (`ModelsClient`), `ctx.http` (`HttpClient`), `ctx.events` (`EventPublisher`),
`ctx.time` (`TimeHelpers`), `ctx.logger`.

Artifact helpers: `ctx.save_artifact(name, data, content_type="application/octet-stream") -> s3_uri`
and `ctx.get_artifact_uri(name) -> s3_uri` (builds
`s3://{data_bucket}/{execution_prefix}/nodes/{instance_id}/artifacts/{name}` — no S3 call).

> **Not yet in the layer (design docs only):** asset lineage helpers such as `register_representation`,
> a metadata-write phase, and `node_run_id`. Verify against `context.py` before using.

## TypeScript handler

`nodejs24.x` nodes use `nodeHandler` from `layers/node-middleware-js`. It runs the same lifecycle
as the Python decorator, in the same order, with the same documents, events and failure
behaviour (`runtime_parity.test.mjs` holds them together):

```typescript
// extensions/nodes/{node-id}/{version}/src/handler.ts
import { nodeHandler, NodeOutput, raiseForStatus } from "../../../../../layers/node-middleware-js/nodejs/node_middleware/index";

export const handler = nodeHandler(async (ctx, inputs) => {
    const source = ctx.subject?.primary().uri;          // resolved before the handler, per `consumes`
    const cred = await ctx.credentials.optional("europeanaIntegration");   // null when unbound
    if (cred) {
        const resp = await ctx.external_http.get("https://api.europeana.eu/record", {
            auth: cred.asHeader("X-Api-Key"),
        });
        if (!resp.ok) throw new Error(`europeana ${resp.status}`);
    }
    return new NodeOutput({ data: { source }, artifacts: { "proxy.webp": bytes } });
});
```

What the JS middleware does for the node, as Python does: `{{secrets.*}}`, `{{subject.*}}`,
`{{assets.*}}` and `{{nodes.*}}` resolution (any miss fails the run); declared-subject resolution;
`ctx.credentials` / `ctx.external_http` with redaction of every secret; the timeout guard (pass `ctx.signal` to
`fetch`/SDK calls and long loops: it aborts when the guard fires, after which `ctx.s3` writes
from the handler are refused with `HandlerAbandonedError`); step
replay for `deterministic` nodes; lineage events. **Not in JS:** Map processors (Python only,
enforced by lint gate G18 and at deploy) and `submit_async_job`.

Package with `package.json` / `tsconfig.json` in `src/`. A node that bundles the layer must list
the SDK clients the middleware imports: `@aws-sdk/client-s3`, `client-eventbridge`,
`client-secrets-manager`, `client-dynamodb`, `lib-dynamodb`, plus the `@smithy` / `@aws-crypto`
signing deps (see `extensions/nodes/source-media-info/1.0.0/src/package.json`).

## Calling the Models Service (AI nodes)

AI nodes (`content_analysis`, `content_generation`) **must not** call Bedrock or any provider SDK.
Route through `ctx.models` (a `ModelsClient` — SigV4 execute-api, adds `X-Tenant-Id` /
`X-Correlation-Id`, unwraps `{data, meta}`):

| Method                      | Endpoint                          |
| --------------------------- | --------------------------------- |
| `ctx.models.invoke(...)`    | `POST /v1/models/invoke`          |
| `ctx.models.embed(...)`     | `POST /v1/models/embed`           |
| `ctx.models.generate_image` | `POST /v1/models/generate/image`  |
| `ctx.models.get_job(jobId)` | `GET /v1/models/jobs/{jobId}`     |

Model references are **tagged** (`alias` / `providerModel` / convenience string). Prompts are
referenced by **stable id + alias**, never by name — the Models Service compiles them via the Prompt
Service:

```python
result = ctx.models.invoke(
    model=config["model"],                       # tagged reference from the model_reference field
    input={"messages": []},
    mode="chat",
    prompt={"type": "prompt_service",
            "promptRef": {"promptId": prompt_id, "alias": alias or "production"},
            "variables": variables},              # {{path}}-interpolated against inputs.data
)
messages = (result.get("output") or {}).get("messages") or []
analysis = messages[0]["content"] if messages else ""
return NodeOutput(data={"analysis": analysis, "provider": result.get("provider"), "usage": result.get("usage")})
```

## Async jobs (task_token pattern)

Long-running work (e.g. MediaConvert) does **not** poll inside a Lambda. Instead:

1. A **submit** node (`lambda`) starts the external job and outputs an `async_job_handle`
   (`{event_source, job_id, ...}`).
2. A **`wait-for-async-job`** node (`execution_pattern: task_token`) registers the SFN task token in
   the pending-jobs DynamoDB table (`PENDING_JOBS_TABLE`; PK `TENANT#{tenant}`, SK
   `JOB#{event_source}#{job_id}`) and pauses the execution.
3. When the completion event arrives, the async-completion router resumes the execution with a
   `completion_result` (`async_job_result`: `job_handle`, `terminal_status`, `output_paths`,
   `terminal_event_ref`).

For Python nodes that themselves are the wait step, the middleware provides
`@async_wait_handler` / `AsyncWaitContext` (`node_middleware.async_wait`). Most authors instead just
wire an existing `wait-for-async-job` node into the pipeline after their submit node.

## Error handling & retries

Fail a node by raising (Python) or throwing (JS). The middleware classifies the error, writes
`error.json` as `{class, message, context, classified}`, publishes a failed `NodeRunCompleted`,
logs one `event=node_run_failed` ERROR line, and re-raises under the contract class name that the
ASL `Retry` / `Catch` match. Returning `NodeOutput(status="failed", error=...)` is the same as
raising `NodePermanentError(error)`.

The classification table is `contracts/errors/error-classes.json`; both runtimes hold the same
table and a test fails if either drifts. In short:

| Raised | Class | Retried |
| --- | --- | --- |
| A contract class (`NodeThrottledError`, `NodeTransientError`, `NodeTimeoutError`, `NodePermanentError`, `NodeContractError`, `NodeCredentialError`) | itself | as the class says |
| HTTP 429 / AWS throttling codes | `NodeThrottledError` | yes |
| HTTP 5xx, connection errors | `NodeTransientError` | yes |
| HTTP 408, `TimeoutError`, client-library timeouts | `NodeTimeoutError` | yes |
| HTTP 400 / 422, `ValueError`, subject refusals, unresolved references | `NodePermanentError` | no |
| HTTP 401 / 403, `AccessDenied*`, secret lookup failures | `NodeCredentialError` | no |
| `KeyError` / `TypeError` / `AttributeError` (handler bugs) | `NodePermanentError`, `classified: false` | no |
| Anything else (incl. `RuntimeError`, HTTP 404 / 409) | `NodeExecutionError`, `classified: false` | yes, capped at 3 |

Prefer `raise_for_status(resp, service=..., action=...)` (Python) / `await raiseForStatus(resp, ...)`
(JS) over `raise RuntimeError(f"... {status}")`, so the status decides the class.

Every failed run emits `NodeFailureCount` with `{NodeId, ErrorClass}`; alarm on
`ErrorClass=NodeExecutionError` for failures the classifier could not attribute.

## Registration & build

Registration is **seed-time**, not CDK-per-node (there is no `LambdaDeployment` like v1).

1. Add the node to **`extensions/nodes/pipeline-node-manifest.json`**:

   ```json
   { "node_id": "my-node", "version": "1.0.0", "runtime": "python3.13",
     "source_path": "extensions/nodes/my-node/1.0.0/src" }
   ```

2. On deploy, the build packages each listed node's `src/` into an artifact and publishes its S3 key
   to SSM at `/{RESOURCE_PREFIX}/{ENVIRONMENT}/pipeline-nodes/{node_id}/{version}/artifact-s3-key`.

3. The **seed_catalog** worker (`backend/src/nodes/workers/seed_catalog/`, run as a CDK Custom
   Resource) `rglob`s every `node-manifest.json`, strips `artifact_path`, validates against
   `NodeVersionDefinition`, resolves the artifact key from SSM (lambda nodes with no artifact are
   skipped; non-lambda nodes proceed), then upserts the node into DynamoDB + OpenSearch and publishes
   `NodeCreated` / `NodeUpdated` events.

> Note: `backend/src/node-build-manifest.json` is a **different** manifest (models-service JS
> Lambdas). Node registration uses `extensions/nodes/pipeline-node-manifest.json`.

## Testing

Tests live in `extensions/nodes/{node-id}/{version}/tests/` with a `conftest.py` that puts the
node `src/` and the real middleware layer on `sys.path` — **no `sys.modules` mocking** (that was v1).

`conftest.py`:

```python
import os, sys
_ROOT  = os.path.dirname(__file__)
_SRC   = os.path.join(_ROOT, "src")
_LAYER = os.path.abspath(os.path.join(_ROOT, "..", "..", "..", "..",
                                      "layers", "node-middleware-python", "python"))
for _p in (_LAYER, _SRC):          # layer first so `from node_middleware import ...` resolves
    if _p not in sys.path:
        sys.path.insert(0, _p)
```

`tests/test_handler.py` — build a real `NodeContext`, inject fakes on its helpers, and call
`execute.__wrapped__(...)` to bypass the Lambda/S3 envelope:

```python
import logging
import pytest
from node_middleware import NodeContext, NodeInput
from handler import execute


class FakeModels:
    def __init__(self, response): self._r = response; self.calls = []
    def invoke(self, **kw): self.calls.append(kw); return self._r


def _ctx(models, config):
    return NodeContext(
        pipeline_id="pipe-1", execution_id="exec-1", correlation_id="corr-1",
        tenant_id="t-1", node_id="my-node", instance_id="inst-1", version="1.0.0",
        config=config, models=models, logger=logging.getLogger("t"),
        data_bucket="bucket-1", execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


def test_happy_path():
    models = FakeModels({"output": {"messages": [{"content": "ok"}]}})
    out = execute.__wrapped__(_ctx(models, {"model": "m", "prompt": {"promptId": "p"}}),
                              NodeInput(data={"article": {"body": "text"}}))
    assert out.data["analysis"] == "ok"
    assert len(models.calls) == 1
```

For AI nodes, add a guard test asserting the handler never imports a provider SDK:

```python
from pathlib import Path
def test_no_provider_sdk():
    src = (Path(__file__).resolve().parents[1] / "src" / "handler.py").read_text()
    assert "boto3" not in src and "bedrock" not in src.lower()
```

- Runtime/tooling: Python `>= 3.13`, `uv` workspace. Test deps include `pytest`, `pytest-xdist`,
  `hypothesis`, `moto[s3,secretsmanager,events]`, `boto3`, `aws-lambda-powertools`, `requests`.
- Run a single node's tests: `python -m pytest extensions/nodes/{node-id}/{version}/tests/ -v`
- For S3/DynamoDB behaviour, use `moto` rather than injecting fakes.

## Troubleshooting

| Symptom                                        | Cause                                              | Fix                                                                            |
| ---------------------------------------------- | -------------------------------------------------- | ------------------------------------------------------------------------------ |
| `ModuleNotFoundError: node_middleware` in test | `conftest.py` missing or wrong layer path          | Ensure `conftest.py` prepends the layer path (4 levels up → `layers/...`).     |
| Node not in the catalog after deploy           | Not listed in `pipeline-node-manifest.json`        | Add the `{node_id, version, runtime, source_path}` entry.                       |
| Lambda node skipped by the seeder              | No artifact key in SSM                             | Confirm the build published `.../pipeline-nodes/{id}/{version}/artifact-s3-key`. |
| `routed_to` rejected                           | `routing_key` not matching `^[a-z0-9_-]{1,64}$`    | Use a lowercase/dash/underscore scalar.                                        |
| AI node test fails "provider SDK"              | Direct `boto3`/bedrock call in handler             | Route through `ctx.models`; remove the SDK import.                             |
| Wrote to wrong S3 location / `PrefixViolationError` | Built an S3 key by hand                        | Use `ctx.save_artifact` / `ctx.get_artifact_uri` / `ctx.execution_prefix`.     |
