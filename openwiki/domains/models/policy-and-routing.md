---
type: Domain Topic
title: Models policy and routing
description: How the Models service resolves a model reference, evaluates the tenant policy,
  orders alias routes, picks a Bedrock inference profile and keeps a pinned Region in the
  deployment's geography.
status: draft
owners:
- media-platform
sources:
- id: policy-checker
  title: backend/src/models/domain/policy-checker.ts
  resource: ../../../backend/src/models/domain/policy-checker.ts
- id: route-selection
  title: backend/src/models/domain/route-selection.ts
  resource: ../../../backend/src/models/domain/route-selection.ts
- id: catalog-resolver
  title: backend/src/models/domain/catalog-resolver.ts
  resource: ../../../backend/src/models/domain/catalog-resolver.ts
- id: inference-profile
  title: backend/src/models/domain/inference-profile.ts
  resource: ../../../backend/src/models/domain/inference-profile.ts
- id: route-chooser
  title: backend/src/models/application/route-chooser.ts
  resource: ../../../backend/src/models/application/route-chooser.ts
- id: location-refused
  title: backend/src/models/domain/location-refused.ts
  resource: ../../../backend/src/models/domain/location-refused.ts
- id: execute-invocation
  title: backend/src/models/application/execute-invocation.ts
  resource: ../../../backend/src/models/application/execute-invocation.ts
- id: prompt-snapshot
  title: backend/src/models/domain/prompt-snapshot.ts
  resource: ../../../backend/src/models/domain/prompt-snapshot.ts
---

# Models policy and routing

## Overview

Every invocation names a model reference. The service resolves the reference to one concrete
provider model, checks the tenant policy against that model, and then calls it. A reference is
either an alias id or a direct `{providerId, providerModelId, region?}` pointer. Both forms are
hydrated from the synced catalog and both are subject to the same policy.

## Rules and behaviour

### Resolution

`resolveModelReference` in `domain/catalog-resolver.ts` follows these rules:

- A direct reference is hydrated from the catalog row of the provider model. A missing row raises
  `NotFoundError`.
- An alias with one route and no conditions resolves to that route without rule evaluation.
- An alias with several routes keeps the routes whose `enabled` is not `false` and whose
  conditions match the request. The conditions are `maxInputTokensLt`, `tenantIdIn`, `latencyTier`
  and `tags`. A `tags` condition matches only when the request carries every listed tag.
  `costTierMax` is accepted and always matches.
- The eligible routes are hydrated in parallel, ordered by the alias strategy, and the first route
  whose model is not `removed` is returned. A route whose model is missing or removed is recorded
  in the routes tried. When no route is usable, resolution raises `AllRoutesFailedError`.
- A `weighted` alias with more than one route must give at least one route a `conditions.weight`
  above 0. A route without a weight is never drawn first and only serves as a fallback.
- The policy is applied afterwards to the one model that resolution returned. A policy refusal
  does not fall through to the next route.

### Route ordering

The routing strategies are `rule_based`, `cost_optimized`, `latency_optimized` and `weighted`.
`orderRoutes` in `domain/route-selection.ts` sorts by priority, by indicative cost, by latency
rank, or in a weighted random order followed by the rest in priority order. It throws for any other value. Alias writes accept only the
four strategies. A route carries `conditions.priority` from 1 to 1,000 and an optional `conditions.weight` from 0 to
10,000. A multi-route alias needs a unique priority on every route. An alias also carries a retry configuration: `maxRetries` 0 to 10 (default 3),
`backoffMultiplier` 1 to 10 (default 2) and `initialDelayMs` 100 to 30,000 (default 1,000).

### Policy evaluation

`policyRefusal` is one pure function. It checks, in this order:

| Order | Check | Refusal code | Condition |
|---|---|---|---|
| 1 | Training eligibility | `MODEL_TRAINS_ON_INPUT` | The model has `trainsOnInput === true` and the policy does not set `allowTrainingEligibleModels` to `true`. |
| 2 | Global cross-Region routing | `GLOBAL_INFERENCE_NOT_ALLOWED` | The model is a Bedrock model whose only route is the global inference profile, and the policy does not set `allowGlobalCrossRegionInference` to `true`. |
| 3 | Reachability | `MODEL_NOT_ALLOWED` | In `allowlist` mode the pattern `{providerId}/{providerModelId}` matches no `allowedModels` entry, or in `blocklist` mode it matches a `blockedModels` entry. Entries are glob patterns where `*` matches any run of characters. Mode `open` and an absent policy allow everything. |
| 4 | Named alias | `DIRECT_REFERENCE_NOT_ALLOWED` | The policy sets `requireNamedAlias` and the request used a direct reference. |

The first two checks run before the `open` mode shortcut. An absent or unconfigured policy
therefore withholds consent: a tenant with no policy is still refused a training-eligible model
and a global-profile-only model. `validateModelPolicy` throws a `ForbiddenError` with status 403.
The option `allowDirectReference`, used by administrative callers such as the model test route,
waives only the named-alias refusal. Because that check runs last, every other check has already
passed when the waiver applies.

`GET` `/models/selectable` evaluates the same function for every candidate and returns the
refusal, so a picker can show it before a run fails.

The policy also carries `allowedLocations` and `allowedJurisdictions`. They apply to runtime
models and are evaluated at deployment choice, not in `policyRefusal`.

### Location policy for runtime models

For a runtime model with several deployments, `RouteChooser` in `application/route-chooser.ts`
picks one deployment. The placement strategy decides the order:

| Strategy | Order |
|---|---|
| `single` | The one member. |
| `active-passive` | The active member. A passive member only when the failover mode is `before-acceptance`. |
| `active-active` | Weighted rendezvous hashing of the job's idempotency key, so one job prefers the same member and a `not_accepted` retry moves to the next. |

`filterByPolicy` then removes candidates in three steps. A deployment in a location that is not
`enabled` (other than home) is counted as unhealthy. A deployment outside the tenant's
`allowedLocations`, or whose jurisdictions share none with `allowedJurisdictions`, is counted as
tenant-excluded. A deployment in a different location from the input is counted as
residency-excluded when the input location declares jurisdictions and the deployment shares none
of them. `rankByInputLocation` puts deployments in the input's own location first. When candidates
existed and every one was excluded for policy or residency, the call is refused with
`MODEL_LOCATION_REFUSED` or `DATA_RESIDENCY_REFUSED`. Both have status 403, are not retryable, and
no input is transferred. The routing decision id is a pure function of its inputs, and the caller
writes the decision to the job item before the call, so a redelivered job repeats the same
decision. Only a `not_accepted` outcome leads to another decision.

### Bedrock inference profiles and Regions

Some Bedrock models are callable only through a system-defined cross-Region inference profile.
`selectInferenceTarget` in `domain/inference-profile.ts` chooses the identifier in this order:

1. An identifier that starts with `global.` is a global route.
2. An identifier that is an ARN or starts with a known prefix (`us-gov.`, `us.`, `eu.`, `apac.`,
   `jp.`, `au.`, `ca.`, `in.`, `global.`) is used as it is.
3. A model that does not require a profile uses the bare identifier.
4. When the row's `inferenceProfileRegion` equals the call's Region, the discovered geographic
   profile is used, otherwise the discovered global profile.
5. Otherwise the identifier is prefixed with the geography derived from the Region.

The catalog sync discovers profiles with `ListInferenceProfiles` per Region and records them on
the row as `geoInferenceProfileId`, `globalInferenceProfileId` and `inferenceProfileRegion`.
`geoProfilePreference` lists the acceptable geographic prefixes of a Region:

| Region | Prefixes |
|---|---|
| `us-gov-*` | `us-gov` |
| `us-*` | `us` |
| `ca-*` | `ca`, `us` |
| `eu-*` | `eu` |
| `ap-northeast-1`, `ap-northeast-3` | `jp`, `apac` |
| `ap-southeast-2`, `ap-southeast-4` | `au`, `apac` |
| `ap-south-1`, `ap-south-2` | `in`, `apac` |
| other `ap-*` | `apac` |

A geographic profile is always preferred over the global one. Whether a global route is permitted
is decided by `policyRefusal`, before any call.

A model pointer may pin a Region. `hydratePointer` keeps a Bedrock pointer's Region only when
`pinnedRegionApplies(pointerRegion, catalogRegion)` is true: both Regions fall in the same
geography, or, when neither has a derived geography, they are the same Region. For this check
`ca-` Regions form their own `ca` geography. Otherwise the catalog row's Region is used, so a
template pinned to `us-east-1` does not send an EU or Canadian deployment's data to the United
States. A pin inside the geography (for example `us-east-1` to `us-west-2`) is kept. Pointers to
providers other than Bedrock keep their Region as given. The Stability image path derives its
profile prefix from the Region the Bedrock client uses, through `toBedrockInvocationId`, when the
bare `stability.` identifier is returned.

### Prompt snapshots

An invocation records what it sent: the resolved alias, the filled slots and the redaction that
was applied (`domain/prompt-snapshot.ts`). The record is the audit source, so a later recompile of
a prompt version does not change what an invocation shows.

## Interfaces

| Route | Use |
|---|---|
| `GET` `/models/selectable` | Candidates for a capability with the refusal reason of each. |
| `GET`, `POST` `/models/policies`, `GET`, `PATCH` `/models/policies/{policyId}` | Read and write the tenant policy. |
| `GET`, `POST` `/models/aliases`, `GET`, `PATCH`, `DELETE` `/models/aliases/{aliasId}` | Manage aliases and their routes. |

## Errors

| Code | Status | Meaning |
|---|---|---|
| `MODEL_TRAINS_ON_INPUT` | 403 | The model's provider tier may train on inputs and the tenant has not allowed it. |
| `GLOBAL_INFERENCE_NOT_ALLOWED` | 403 | The model is reachable only through the global profile. |
| `MODEL_NOT_ALLOWED` | 403 | The allowlist or blocklist refuses the model. |
| `DIRECT_REFERENCE_NOT_ALLOWED` | 403 | The tenant requires a named alias. |
| `MODEL_LOCATION_REFUSED` | 403 | Every deployment is excluded by the tenant's location policy. |
| `DATA_RESIDENCY_REFUSED` | 403 | Every remaining deployment is in a jurisdiction the input may not move to. |
| `MODEL_REMOVED` | 410 | The model row is `removed`. |
| `MODEL_NOT_INVOCABLE` | 422 | The catalog marks the row as not callable, for example with an `unsupportedReason`. |
| `MODEL_ACCESS_REQUIRED` | 422 | The provider has not granted the account access to the model. |

## Related

- [Catalog](catalog.md)
- [Invocation](invocation.md)
- [Runtime models](runtime-models.md)
- [Providers](providers.md)
