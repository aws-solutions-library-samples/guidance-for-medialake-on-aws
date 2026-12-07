---
type: Domain Topic
title: Models providers
description: The provider adapters of the Models service, the TwelveLabs, Bedrock Pegasus, Meta,
  ElevenLabs, fal and Higgsfield integrations, and the safe fetch rules for untrusted URLs.
status: draft
owners:
- media-platform
sources:
- id: provider-adapters
  title: backend/src/models/infra/provider-adapters.ts
  resource: ../../../backend/src/models/infra/provider-adapters.ts
- id: twelvelabs-client
  title: backend/src/models/infra/twelvelabs-client.ts
  resource: ../../../backend/src/models/infra/twelvelabs-client.ts
- id: pegasus-adapter
  title: backend/src/models/infra/pegasus-adapter.ts
  resource: ../../../backend/src/models/infra/pegasus-adapter.ts
- id: bedrock-pegasus-adapter
  title: backend/src/models/infra/bedrock-pegasus-adapter.ts
  resource: ../../../backend/src/models/infra/bedrock-pegasus-adapter.ts
- id: twelvelabs-embed
  title: backend/src/models/infra/twelvelabs-embed.ts
  resource: ../../../backend/src/models/infra/twelvelabs-embed.ts
- id: sync-meta
  title: backend/src/models/workers/catalog-sync/sync-meta.ts
  resource: ../../../backend/src/models/workers/catalog-sync/sync-meta.ts
- id: transcription-adapters
  title: backend/src/models/infra/transcription-adapters.ts
  resource: ../../../backend/src/models/infra/transcription-adapters.ts
- id: elevenlabs-adapter
  title: backend/src/models/infra/elevenlabs-adapter.ts
  resource: ../../../backend/src/models/infra/elevenlabs-adapter.ts
- id: safe-fetch
  title: backend/src/models/infra/safe-fetch.ts
  resource: ../../../backend/src/models/infra/safe-fetch.ts
- id: provider-artifact-hosts
  title: backend/src/models/infra/provider-artifact-hosts.ts
  resource: ../../../backend/src/models/infra/provider-artifact-hosts.ts
- id: ai-sdk-download
  title: backend/src/models/infra/ai-sdk-download.ts
  resource: ../../../backend/src/models/infra/ai-sdk-download.ts
- id: inference-profile
  title: backend/src/models/domain/inference-profile.ts
  resource: ../../../backend/src/models/domain/inference-profile.ts
- id: test-route
  title: backend/src/models/api/routes/test-model.ts
  resource: ../../../backend/src/models/api/routes/test-model.ts
---

# Models providers

## Overview

Each provider type has an adapter that translates a provider-neutral request into the provider's
wire format. `infra/provider-adapters.ts` selects the adapter. Text and chat providers that speak
an OpenAI-compatible protocol (Fireworks, Meta, fal, custom and internal) are called through the
AI SDK on the Chat Completions API. Bedrock uses the AWS SDK. TwelveLabs, ElevenLabs, AudioShake,
Higgsfield and Hugging Face use their own clients.

## Rules and behaviour

### AI SDK usage

- Token counts for billing come from the provider's own usage report (`usage.raw`, read by
  `infra/ai-usage.ts`), not from the SDK's normalized `inputTokens`. The normalized count includes
  cache-read and cache-write tokens, which are priced separately. Cache token counts come from the
  same report.
- OpenAI-compatible providers are called with `.chat(id)` so that they use Chat Completions
  instead of the OpenAI Responses API.
- Compiled prompts keep their system messages inside `messages`.
- A 422 `details` list names each failing field path.

### TwelveLabs (SaaS)

The catalog sync lists `pegasus1.5` (generative; video, image and text in, text out), `marengo3.5`
(embedding) and `pegasus1.2` (deprecated) under the provider `twelvelabs`.

- Requests go to `https://api.twelvelabs.io/v1.3` with the tenant key in the `x-api-key` header.
  An endpoint override must be `https://`, because every request carries the key.
- Each request times out after 20 seconds. Status 5xx and 429 are retryable, so a rate-limited
  job is re-driven rather than failed.
- Video analysis and embeddings run on the async worker. The `analyze-video` node calls Pegasus.
  Marengo 3.5 vectors go to indexes declared with `embeddingSpace: marengo-3.5`.
- Every invocation records the prompt and model identity it used, and saving generated media
  declares a provenance stamp first. See [Provenance](../../concepts/provenance.md).

### TwelveLabs Pegasus on Amazon Bedrock

Pegasus 1.5 is also a Bedrock model, `twelvelabs.pegasus-1-5-v1:0`, called with IAM instead of a
TwelveLabs key.

- Bedrock serves it only through a system-defined cross-Region inference profile. That is a
  geographic profile where the Region has one and otherwise only the global profile. The catalog
  sync records the discovered profiles on the row. See
  [Policy and routing](policy-and-routing.md).
- `invokeVideoAnalysis` sends a Bedrock Pegasus model to the Bedrock Pegasus adapter whatever the
  `mode`, so a `chat` request never reaches the Converse path, which cannot carry a video.
- The queued `video_analysis` processor gives it the worker's own deadline. Bedrock has no task
  API, so one pickup makes one streamed call (`InvokeModelWithResponseStream`) that runs for the
  whole analysis. The synchronous `/invoke` path has a budget of about 24 seconds and refuses
  segmentation with `PEGASUS_ASYNC_REQUIRED`.
- The destination profile matches the TwelveLabs one (segment definition arrays and entity anchors
  with reference images), so `analyze-video` prompts work against either destination. Only
  `requiresCredentials` differs.
- `mediaSource.s3Location` needs a `bucketOwner` account id (`MEDIA_BUCKET_OWNER_ACCOUNT_ID`), and
  the object must be in the call's Region and at most 2 GiB. Per-definition time ranges are refused
  with a typed error, because the provider accepts and ignores them. A segmentation answer cut off
  at the token limit counts as a failed call.
- Cost is metered per video second (`input.mediaDurationSec`, at most 7 days) plus output tokens.
- The admin test route limits a Bedrock Pegasus 1.5 `video-analyze` test to the first 60 seconds.
  Pegasus 1.2 refuses `start_time` and `end_time`, so a 1.2 test analyses the whole video.

### Meta

- Discovery is Meta's OpenAI-shaped `GET /v1/models`, which returns only `id`, `created`,
  `object` and `owned_by`. Family, modality and rates are therefore declared in code
  (`familyFor` and `price-seed.ts`).
- Chat is OpenAI-compatible with a bearer key. Speech to text uses Meta's `POST /v1/asr/transcribe`
  with a multipart WAV, in `transcription-adapters.ts`. Embedding is refused, because the family has
  no embedding model.
- A model id that ends with `-contributor` is a contributor tier model. `isContributorTier` maps it
  to `trainsOnInput: true` at the catalog boundary, so the policy gate and the interface never see
  the suffix.

### ElevenLabs, fal and Higgsfield

- ElevenLabs is called over REST by `elevenlabs-adapter.ts`. It has no chat or embedding surface.
- The Higgsfield and fal adapters take image-to-video input from library assets, call only trusted
  status and cancel hosts, and report classified failures instead of `INTERNAL_ERROR`.
- Provider results are downloaded through `fetchFalArtifact`, with per-provider hosts defined in
  `provider-artifact-hosts.ts` and a size cap of 512 MiB.
- `POST` `/models/generate/image` accepts `callerContext`.

### Hugging Face (router)

The `huggingface` provider reaches Hub models that downstream inference providers serve, through
the Hugging Face router at `router.huggingface.co`.

- The catalog sync creates one row per Hub model and downstream pair that the provider allows. The
  models are the shipped `remote` list plus the provider's `allowedModels`, and the downstreams are
  its `allowedDownstream`. A pair needs a live, non-adapter mapping for a supported task
  (`text-to-image`, `image-to-image`, `text-to-video` and the other tasks of the shipped catalog).
  The sync reads each model with `GET` `/api/models/{repo}` without a token, at a concurrency of 8
  and a timeout of 15 seconds per request.
- A row whose model or downstream left the allowlist is removed directly. A row whose mapping
  stopped being live goes through the removal guard on [Catalog](catalog.md).
- Rows are unpriced unless an operator override exists, because the router passes provider rates
  through and reports no per-request cost for these tasks.
- Every call runs the invoke-time checks first and fails closed. A downstream whose data posture is
  `unknown` counts as `trainsOnInput: true`. An accepted request that cannot be finished fails with
  `PROVIDER_INCOMPLETE_RESPONSE` and is not retried or resubmitted.
- The transport asserts that the URL is `https` on exactly `router.huggingface.co` before the
  request carries the token. Completion is driven one step per job re-drive, and output artifacts
  are downloaded afterwards without credentials.
- The catalog sync runs a token check for the provider and records the outcome in the provider
  configuration. An invocation refuses with `PROVIDER_AUTH_FAILED` when the token is not valid.

Hub models that run in the deployment's own account are a different mechanism. See
[Runtime models](runtime-models.md).

### Marketplace subscription

Bedrock subscribes the account to a third-party model on first use, through the invoking role.
The models API and the async job worker therefore hold `aws-marketplace:Subscribe` and
`aws-marketplace:ViewSubscriptions` on all resources. A test in
`infra/tests/stacks/test_models_service_stack.py` fails when another role in the stack gains the
actions or either holder loses them.

### Safe fetch

`infra/safe-fetch.ts` fetches every URL that a caller supplies or a provider returns. The rules are:

- Only `https` URLs are fetched.
- Every address the name resolves to must be public. Private, loopback, link-local, carrier-grade
  NAT, unique-local, multicast, unspecified and reserved ranges are refused, as are the cloud
  metadata addresses `169.254.169.254` and `fd00:ec2::254`. The check covers IPv4-mapped and
  compatible forms, SIIT, NAT64 and 6to4. Local-use NAT64 `64:ff9b:1::/48` and Teredo `2001::/32`
  are refused outright.
- Name resolution counts against one deadline.
- The connection is pinned to the validated address with a fixed lookup, and TLS still verifies the
  host name.
- Redirects are followed by hand, at most 3, and each target is validated again. Credential
  headers are dropped on a cross-origin redirect.
- A `Content-Length` precheck and a streamed byte cap bound the body. Host and content type
  allowlists are optional.

Callers are provider artifact downloads (512 MiB cap), caller input images (`asset-resolver`, 50
MiB cap), Meta ASR audio, Bedrock test images, Pegasus reference images, the S3 stream copy and the
AI SDK media download (25 MiB cap in place of the SDK's 2 GiB). Presigned URLs that the service
mints for its own assets, and fixed provider and AWS endpoints, use plain `fetch`.

## Interfaces

Provider adapters are internal. Callers reach them through [Invocation](invocation.md).

## Limits

| Limit | Value |
|---|---|
| TwelveLabs request timeout | 20 seconds |
| Bedrock Pegasus object size | 2 GiB |
| Bedrock Pegasus synchronous budget | about 24 seconds |
| Pegasus admin test window | 60 seconds |
| Safe fetch redirects | 3 |
| Provider artifact download | 512 MiB |
| Untrusted input image | 50 MiB |
| AI SDK media download | 25 MiB |

## Related

- [AudioShake](audioshake.md)
- [Catalog](catalog.md)
- [Pricing and cost](pricing-and-cost.md)
- [Policy and routing](policy-and-routing.md)
