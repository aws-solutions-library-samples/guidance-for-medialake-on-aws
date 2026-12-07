---
type: Domain Topic
title: Models pricing and cost
description: How the Models service measures usage, prices it with rate cards, resolves AWS Price
  List rates, aggregates cost and serves rates to other domains.
status: draft
owners:
- media-platform
sources:
- id: models-domain-types
  title: backend/src/models/domain/models.ts
  resource: ../../../backend/src/models/domain/models.ts
- id: cost-calculator
  title: backend/src/models/domain/cost-calculator.ts
  resource: ../../../backend/src/models/domain/cost-calculator.ts
- id: cost-units
  title: backend/src/models/domain/cost-units.ts
  resource: ../../../backend/src/models/domain/cost-units.ts
- id: pricing-gateway
  title: backend/src/models/infra/pricing-gateway.ts
  resource: ../../../backend/src/models/infra/pricing-gateway.ts
- id: compute-pricing
  title: backend/src/models/infra/compute-pricing.ts
  resource: ../../../backend/src/models/infra/compute-pricing.ts
- id: sync-pricing
  title: backend/src/models/workers/catalog-sync/sync-pricing.ts
  resource: ../../../backend/src/models/workers/catalog-sync/sync-pricing.ts
- id: price-seed
  title: backend/src/models/domain/price-seed.ts
  resource: ../../../backend/src/models/domain/price-seed.ts
- id: cost-repository
  title: backend/src/models/infra/cost-repository.ts
  resource: ../../../backend/src/models/infra/cost-repository.ts
- id: cost-aggregator
  title: backend/src/models/workers/cost-aggregator/index.ts
  resource: ../../../backend/src/models/workers/cost-aggregator/index.ts
- id: get-rates
  title: backend/src/models/api/routes/get-rates.ts
  resource: ../../../backend/src/models/api/routes/get-rates.ts
- id: get-cost
  title: backend/src/models/api/routes/get-cost.ts
  resource: ../../../backend/src/models/api/routes/get-cost.ts
- id: get-usage
  title: backend/src/models/api/routes/get-usage.ts
  resource: ../../../backend/src/models/api/routes/get-usage.ts
---

# Models pricing and cost

## Overview

Every invocation records the quantities it consumed and the cost that follows from them. A model
has a rate card, and cost is the sum of each measured quantity divided by its unit scale and
multiplied by the matching rate. Cost is an amount or a stated reason why the amount is unknown. It
is never an assumed zero.

## Rules and behaviour

### Usage units

`UsageQuantities` has one optional field per billable unit. An absent field means the quantity was
not measured, and a field with the value 0 is a measurement. A transcription therefore records
seconds of audio and no token fields.

| Unit | Rate field | Quoted per |
|---|---|---|
| `inputTokens`, `outputTokens`, `speechInputTokens`, `speechOutputTokens`, `cacheReadTokens`, `cacheWriteTokens` | `inputPer1kTokens`, `outputPer1kTokens`, `cacheReadPer1kTokens`, `cacheWritePer1kTokens` | 1,000 tokens |
| `images` | `perImage` | image |
| `megapixels` | `perMegapixel` | megapixel |
| `inferenceSteps` | `perInferenceStep` | step |
| `audioSeconds` | `perAudioSecond` | second |
| `videoSeconds` | `perVideoSecond` | second |
| `characters` | `per1kCharacters` | 1,000 characters |
| `requests` | `per1kRequests` | 1,000 requests |
| `computeSeconds` | `perComputeSecond` | second |
| `outputs` | per output rate | output |
| `credits` | `perCredit` | credit of the provider |

### Cost result

`calculateCost` takes the measured, non-zero quantities and the units that the caller expected the
invocation to consume. A result is either a total or an unknown amount with one of four reasons:

| Reason | Meaning |
|---|---|
| `PRICING_UNAVAILABLE` | The model has no rate card. |
| `UNPRICED_UNIT` | The rate card has no rate for a unit that the invocation consumed. |
| `USAGE_UNAVAILABLE` | The model bills for a unit that nobody measured. |
| `USAGE_INVALID` | A quantity is `NaN`, infinite or negative. |

An invocation with no measured quantity at all is unknown, not free. The caller declares the
expected unit because a rate card cannot say what an invocation consumed: a model with both a token
rate and an image rate would otherwise price a text-only call as complete.

A rate card records its source. The sources, from strongest to weakest, are `operator-override`,
`aws-price-list`, `fal-api`, `fireworks-api` and `repository-seed`. The seed holds prices that a
provider publishes but whose rate API does not expose them, and it loses to every other source.

### Rate synchronization

The catalog sync prices rows through `sync-pricing.ts`. It writes a rate only when the rate
changed, and a changed rate appends to the price history. The sync preserves the stored `pricing`
when it rewrites a row for another reason, so a failed rate resolution does not leave a model
unpriced.

**Bedrock.** `pricing-gateway.ts` reads both AWS Price List catalogs: `AmazonBedrock` (the model
is in the usage type, older generations) and `AmazonBedrockFoundationModels` (the model is in
`servicename`, current models). Every on-demand dimension passes through one classifier,
`classifyUsagetype`. It reads the side (input, output, cache read, cache write), the billing
variant, the scope and the cache-write time to live from the words of the usage type. The scope is
regional or global (`_Global-Units`, `_global_standard`, `-cross-region-global`, `-global-flex`).
The cache TTL is the default, 30 minutes (`-30m-`) or one hour (`CacheWrite1h...`,
`cache_write_tokens_1h_...`). The newer `input_tokens_standard-Units` spelling files the same as
`InputTokenCount-Units`.

Prices accumulate per layer. `resolveRate` overlays the layers in a fixed order: `regional`,
`regional-30m`, `regional-1h`, `global`, `global-30m`, `global-1h`. Each field comes from the
first layer that published it, so the stored rate is the one documented for the regional inference
profile the service invokes through, not whichever page arrived last. The plain token pair comes
from one scope: regional when regional published either side, otherwise global. A regional input is
never paired with a global output. A longer cache TTL fills in only when nothing shorter is
published. Long-context prices (`..._long_ctx_...`) are counted and skipped, because nothing
records which context window a call fell into. `toFieldScale` multiplies before it divides, so a
price of 3.30 per million tokens stores as exactly 0.0033 per thousand.

**Models hosted by the deployment.** `compute-pricing.ts` prices in-account models and Amazon
Transcribe from the AWS Price List:

| Model | Rate |
|---|---|
| SageMaker async endpoint | `perComputeSecond`: the instance's hosting price per hour divided by 3,600, charged on the seconds the container reports holding the GPU. Startup and idle time before scale-in are endpoint standby and are not attributed to a job. |
| Lambda container | `perComputeSecond` from the memory size and the first-tier GB-second rate of the architecture, plus `per1kRequests`, charged on Lambda's billed duration. |
| Amazon Transcribe batch | `perAudioSecond`. Diarization is included in the rate. |

**Other providers.** Fal and Fireworks rates come from their APIs. Meta rates are declared in
`price-seed.ts`. AudioShake has only operator overrides, and its separation cost is unknown until
one exists. See [AudioShake](audioshake.md).

**Infrastructure rates.** The nightly sync also refreshes rates for AgentCore runtime, memory and
gateway dimensions (`agentcore_runtime`, `agentcore_memory_events`, `agentcore_memory_retrievals`,
`agentcore_memory_storage`, `agentcore_memory_storage_custom`, `gateway_invocations`,
`gateway_search`, `gateway_tool_indexing`).

### Caller cost attribution

`ModelInvoked` carries `sourceService` and `callerContext`, including `executionId` and
`nodeRunId`. A subscriber attributes its own spend from these fields, so no domain reads another
domain's store. `GET` `/models/usage` groups spend by `sourceService` and by nothing else, because
choosing which `callerContext` field identifies the thing that cost money would interpret another
domain's ids.

### Cost aggregates

The `cost-aggregator` Lambda consumes `ModelInvoked` events. For each event one transaction claims
a dedup marker and adds to a monthly aggregate and a daily aggregate for the provider model. A
redelivered event cancels the transaction and changes nothing. Money accumulates as an integer
number of pico-dollars, and the read client returns numbers as exact decimal strings, because a
sum passes the safe integer range of a JavaScript number at about 9,007 dollars. Monthly aggregates
never expire. Daily aggregates and dedup markers expire (see [Data model](data-model.md)).

### Rates for other domains

`GET` `/models/pricing/rates` serves versioned rates so that any domain can price its own cost
facts without owning prices or copying the formula. The query requires `region` and `dimension`,
and accepts `provider` (default `bedrock`) and `resourceId`. The model dimensions are
`model_tokens`, `model_images`, `model_audio`, `model_video`, `model_characters`, `model_compute`,
`model_outputs` and `model_requests`. The infrastructure dimensions are listed above. A response
carries a rate version and an effective date, which the consumer pins on each cost fact so that a
later price change does not rewrite history. `model_credits` is not served. The shared utilities
client `shared_utilities.rates.RatesClient` consumes the route and caches per Region.

## Interfaces

| Route | Content |
|---|---|
| `GET` `/models/usage` | Rolling summary from invocation records (7-day window) by model and by `sourceService`, with totals. |
| `GET` `/models/usage/cost` | Durable spend from the aggregates. `granularity` is `month` (default) or `day`. `from` and `to` are inclusive period bounds (`yyyy-MM` or `yyyy-MM-dd`) and are given together or not at all. |
| `GET` `/models/usage/models/{modelId}` | Usage of one model. |
| `GET` `/models/pricing/rates` | Versioned rates. |
| `GET` `/models/invocations` | Invocation history. See [Invocation history](invocation-history.md). |

## Errors

| Code | Status | Meaning |
|---|---|---|
| `VALIDATION_ERROR` | 400 | A required query parameter such as `region` or `dimension` is missing. |

## Related

- [Data model](data-model.md)
- [Providers](providers.md)
- [Invocation history](invocation-history.md)
- [Events](events.md)
