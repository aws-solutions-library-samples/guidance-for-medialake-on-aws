---
type: Domain Topic
title: Models invocation
description: The invocation routes of the Models service, the shared invocation pipeline, request
  validation, idempotency, structured output checking and saving generated media.
status: draft
owners:
- media-platform
sources:
- id: models-router
  title: backend/src/models/api/router.ts
  resource: ../../../backend/src/models/api/router.ts
- id: invoke-route
  title: backend/src/models/api/routes/invoke.ts
  resource: ../../../backend/src/models/api/routes/invoke.ts
- id: embed-route
  title: backend/src/models/api/routes/embed.ts
  resource: ../../../backend/src/models/api/routes/embed.ts
- id: test-route
  title: backend/src/models/api/routes/test-model.ts
  resource: ../../../backend/src/models/api/routes/test-model.ts
- id: models-api-schemas
  title: backend/src/models/api/models.ts
  resource: ../../../backend/src/models/api/models.ts
- id: execute-invocation
  title: backend/src/models/application/execute-invocation.ts
  resource: ../../../backend/src/models/application/execute-invocation.ts
- id: enqueue-job
  title: backend/src/models/application/enqueue-job.ts
  resource: ../../../backend/src/models/application/enqueue-job.ts
- id: idempotency
  title: backend/src/models/application/idempotency.ts
  resource: ../../../backend/src/models/application/idempotency.ts
- id: contract-executor
  title: backend/src/models/infra/contract-executor.ts
  resource: ../../../backend/src/models/infra/contract-executor.ts
- id: schema-validator
  title: backend/src/models/domain/schema-validator.ts
  resource: ../../../backend/src/models/domain/schema-validator.ts
- id: save-generated
  title: backend/src/models/application/save-generated.ts
  resource: ../../../backend/src/models/application/save-generated.ts
- id: intake-root
  title: backend/src/models/domain/intake-root.ts
  resource: ../../../backend/src/models/domain/intake-root.ts
---

# Models invocation

## Overview

Callers invoke models through a small set of routes. A route validates the request, resolves the
model reference, checks the tenant policy and either runs the invocation inline or queues it as a
job. Both paths run the same pipeline, `executeInvocation`, so cost, attribution and output
enforcement are identical.

## Rules and behaviour

### Invocation pipeline

`executeInvocation` runs these steps in order: resolve the target, check the model status, check
the policy, compile the prompt, resolve credentials, apply the destination gates, translate the
prompt to the provider's wire shape, call the provider, enforce the output contract, calculate
cost, write the invocation record and publish `ModelInvoked`. It raises typed errors and never
builds an HTTP response. The route renders the error as a status code, and the worker renders the
same error as a job record and an event. `application/error-outcome.ts` is the single mapping from
an error to a status, a code and a retry flag. `ModelInvocationFailed` is published by the caller,
because the worker must pair it with `ModelJobCompleted`.

The destination gates run before the call so that a prompt a destination cannot honour fails
before any provider charges for it. A destination profile states whether the destination supports
roles, tools, structured output, segmentation, entity anchors and prompt caching, and which
enforcement modes it accepts.

### Routes

| Route | Mode | Execution |
|---|---|---|
| `POST` `/models/invoke` | `chat`, `image-generate`, `image-process`, `audio-transcribe`, `video-analyze`, `audio-separate`, `audio-structure`, `audio-segment`, `audio-embed`, `text-segment`, `audio-align`, `audio-diarize`, `audio-detect-music`, `audio-identify-music`, `custom` (default `chat`) | Inline, or queued when `async` is true. |
| `POST` `/models/embed` | Embedding | Inline for text. Queued with `async: true`, and always queued for async-only models. |
| `POST` `/models/rerank` | Reranking | Inline. |
| `POST` `/models/decide` | Typed questions about a state | Inline. |
| `POST` `/models/vision` | Image classification and detection | Inline. |
| `POST` `/models/segment` | Instance segmentation | Queued. Accepts `waitSeconds` (0 to 25). |
| `POST` `/models/generate/image`, `/generate/audio`, `/generate/video` | Generation | Queued. Accept `waitSeconds` (0 to 25). |
| `POST` `/models/batch` | Batch inference | Queued. |
| `POST` `/models/test` | One-shot model check | Inline. |

A queued submission returns 202 with `jobId`, `status` and `statusUrl`. The caller reads the job
with `GET` `/models/jobs/{jobId}`. A caller that cannot sleep may pass `waitSeconds` (0 to 25) to
hold the read until the job finishes or the wait ends. The read reports the effective status: a
job past its deadline without a live lease reads as `failed` with `JOB_TIMEOUT`.

`async` is accepted as the query parameter `async` or as the body field `async`. The query value
must be `true` or `false` and the body value a boolean. Conflicting values are refused. `stream` cannot be combined with `async`. A queued
`audio-transcribe` request takes the job type that fits its provider: Amazon Transcribe runs as a
batch job, while other transports answer within the worker.

**`/invoke`.** `chat` mode takes `messages` (at least one) or a `prompt_service` reference, `tools`,
`toolChoice` (`auto`, `required`, `none`), `temperature` (0 to 2), `maxTokens` (1 to 1,000,000)
and `reasoning.effort` (`low`, `medium`, `high`). A prompt reference resolves through the Prompts
service, and a history of at most 200 turns may accompany it. A media part is an `s3` object, a
`url` or an `asset` reference with an optional `accepts` list of at most 8 representation roles. An
audio asset reference with no `accepts` resolves `proxy/audio`, then `proxy/viewing`, then
`source/original`, so a video's audio proxy is sent in place of its video.

**`/embed`.** Items carry a modality (`text`, `image`, `video`, `audio`). Inline embedding covers
text only. A synchronous request for another modality, or for a model that has no synchronous entry
point, is refused with 409 `ASYNC_REQUIRED` instead of answering in a different shape. Marengo
models are async-only and are the only models that embed video and audio. Media options include
`embeddingOptions` (`visual`, `audio`, `transcription`), `embeddingScopes` (`clip`, `asset`) and
fixed or dynamic segmentation.

**`/rerank`.** Takes a `query` of up to 4,096 characters and 1 to 100 `documents` of up to 8,192
characters each. It returns a score per document with the index of the document, never a reordered
list, so the caller keeps the ordering. `rerank` is a declared capability, and a model that does
not declare it is refused with 422.

**`/decide`.** Takes a `state` (text or an object, at most 64,000 characters), up to four `images`
and named `questions` of kind `noul` (yes or no), `choice` or `score`. It returns a probability
distribution per question and a calibrated confidence. The model must declare the `decide`
capability.

**`/vision` and `/decide` images.** Every image reference must be an `s3://` URI under the caller's
tenant prefix in the derived bucket or the pipeline bucket, because the inference function's role
reads the object, not the caller. `/vision` takes 1 to 8 images, `topK` 1 to 20 and a `threshold`
from 0 to 1.

**`/test`.** Runs one minimal invocation and returns a structured verdict. Provider failures
return HTTP 200 with `ok: false` and a code, a message and a hint. The test type is derived from the
model's modalities when the caller does not give one. A Bedrock Pegasus 1.5 `video-analyze` test
analyses only the first 60 seconds of the video, so latency does not grow with the length of the
asset. A model that is gated (`MODEL_ACCESS_REQUIRED`) or async-only (`ASYNC_ONLY`) is not called,
so a test never spends provider credits on them.

**Caller attribution.** The `X-Source-Service` header names the calling service, and the optional
`callerContext` carries the caller's own ids: `agentId`, `agentVersion`, `sessionId`, `turnId`,
`pipelineId`, `nodeId`, `executionId`, `nodeRunId` and `runtimeArn`. The service records both on
the invocation and in `ModelInvoked`, and does not interpret the ids. `nodeRunId` joins a ledger
row to the pipeline node run that produced it. The header is not an authenticated identity on its
own.

### Idempotency

A queued submission has a job id derived from an idempotency key. The key is the `Idempotency-Key`
header (trimmed, at most 256 characters) when present. Otherwise the service derives a key by
hashing the tenant, the invocation type and the canonical request body inside a 5-minute window.
Two identical requests without keys in the same window therefore collapse into one job. A
submission that matches an existing job reports that job's real status and, for a failed job, its
error, so a retry resubmits instead of waiting on a dead job.

### Structured output

A model with the `native_structured_output` contract mode generates an object under a JSON
Schema. The SDK's schema carries no validator, so a provider can answer `{}` to a schema with
required properties. `contract-executor.ts` therefore checks the object:

- A violation, such as a missing required property, earns one repair retry. The retry repeats the
  constrained call with the model's previous answer and the list of violations.
- Whatever remains after the retry is reported in `diagnostics.schemaViolations` with
  `contractAttempts: 2`, and is not thrown. When the retry yields nothing parseable, the first
  object is returned with its violations. Both attempts are billed.
- The check ignores `pattern` and `format`, because ignoring them can only miss a violation. It
  does not run at all when the schema uses `anyOf`, `allOf`, `oneOf`, `not`, `if`/`then`/`else`,
  `patternProperties`, `dependentSchemas`, `dependentRequired` or a remote `$ref`.
- The keyword scan does not read a property name as a keyword. Keys under `properties`, `$defs`,
  `definitions`, `patternProperties` and `dependentSchemas` are names, and values under `enum`,
  `const`, `default` and `examples` are data.
- `native_tool_schema` uses the same narrower test and reports violations without a retry.
  `post_hoc_validate` uses the same scan.

An answer the SDK cannot parse at all fails the invocation with
`Model did not produce a schema-conformant object`.

### Saving generated media

`POST` `/models/jobs/{jobId}/save` copies a job's generated media into a managed storage root. It
requires `assets:create`, because the lasting effect is a new library asset. The save is a tagged
S3 copy into a connector-watched bucket. The connector's ingest path registers the asset and runs
the default pipelines, so the Models service never publishes `AssetCreated`.

- The copy carries `medialake-model-*` object tags (provider, model, job, source asset ids, intent)
  and a `medialake-context` tag, `shared_media` or `user_media`.
- The intent is `new_asset`, `derivative_of`, `representation_of` or `version_of`.
  `representation_of` and `version_of` require exactly one source asset, and `version_of` also
  requires a `representationId`. `derivative_of` sets no representation pointer, because it creates
  a new asset. A single `sourceAssetId` is accepted and normalized to the array.
- The owner is `shared` or `user`.
- Each saved object is reported with `rootId`, `bucket` and `key`. The root id is the managed intake
  connector's id, a UUIDv5 of the tenant and the intake bucket, computed as the connectors domain
  computes it. A caller can look the object up with `GET` `/assets/by-location?rootId=&key=`.

## Interfaces

See the table of routes above and [API](api.md). The permissions are `models:invoke` for every
invocation route, `models:read` for job reads and `assets:create` for the save route.

## Errors

| Code | Status | Meaning |
|---|---|---|
| `VALIDATION_ERROR` | 422 | The request failed schema validation. |
| `MODEL_REMOVED` | 410 | The model is removed. |
| `MODEL_NOT_INVOCABLE` | 422 | The model row cannot be called. |
| `MODEL_ACCESS_REQUIRED` | 422 | The provider has not granted access. |
| `MODEL_CAPABILITY_UNSUPPORTED`, `CAPABILITY_NOT_DECLARED` | 422 | The model does not provide the requested capability. |
| `MISSING_CREDENTIALS` | 422 | The provider has no usable credential. |
| `ASYNC_REQUIRED` | 409 | The model or modality has no synchronous path. |
| `PEGASUS_ASYNC_REQUIRED` | 409 | A Pegasus segmentation request ran on the synchronous path. |
| `MODEL_TIMEOUT` | 504 | The provider did not answer in time. |
| `JOB_TIMEOUT` | 504 | A job exceeded its deadline. |

The policy refusals are listed on [Policy and routing](policy-and-routing.md).

## Related

- [Async jobs](async-jobs.md)
- [Providers](providers.md)
- [Pricing and cost](pricing-and-cost.md)
- [Prompts](../prompts/overview.md)
