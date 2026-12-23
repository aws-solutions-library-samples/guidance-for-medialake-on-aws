---
type: Domain Topic
title: Pipeline validation
description: The checks that run on a pipeline definition at save, at validate and at deploy, and the
  error codes they return.
status: draft
owners:
- media-platform
sources:
- id: validation
  title: backend/src/pipelines/domain/validation.py
  resource: ../../../backend/src/pipelines/domain/validation.py
- id: validate-pipeline
  title: backend/src/pipelines/api/routes/validate_pipeline.py
  resource: ../../../backend/src/pipelines/api/routes/validate_pipeline.py
- id: catalog-helpers
  title: backend/src/pipelines/api/routes/_catalog.py
  resource: ../../../backend/src/pipelines/api/routes/_catalog.py
- id: trigger-loops
  title: backend/src/pipelines/domain/trigger_loops.py
  resource: ../../../backend/src/pipelines/domain/trigger_loops.py
- id: trigger-form
  title: backend/src/pipelines/domain/trigger_form.py
  resource: ../../../backend/src/pipelines/domain/trigger_form.py
- id: node-settings
  title: backend/src/pipelines/domain/node_settings.py
  resource: ../../../backend/src/pipelines/domain/node_settings.py
- id: step-settings
  title: backend/src/pipelines/domain/step_settings.py
  resource: ../../../backend/src/pipelines/domain/step_settings.py
- id: prompt-bindings
  title: backend/src/pipelines/domain/prompt_bindings.py
  resource: ../../../backend/src/pipelines/domain/prompt_bindings.py
- id: pipeline-name
  title: backend/src/pipelines/domain/pipeline_name.py
  resource: ../../../backend/src/pipelines/domain/pipeline_name.py
- id: deploy-handler
  title: backend/src/pipelines/workers/deploy_pipeline/handler.py
  resource: ../../../backend/src/pipelines/workers/deploy_pipeline/handler.py
---

# Pipeline validation

## Overview

Validation is pure Python in `backend/src/pipelines/domain/`. It never talks to the Nodes catalog. A caller
resolves node definitions through the catalog client and passes them in. The same functions run in three
places: the save routes, `POST /pipelines/validate`, and the validate step of the deploy worker, so a
definition that passes one passes the others.

## Rules and behaviour

**Where the checks run.**

| Place | Behaviour |
|---|---|
| Create, update, clone | The route validates and answers `400` with code `PIPE_VALIDATION_FAILED`. The `details` array holds one `{code, message, instanceId?, field?}` entry per error. |
| `POST /pipelines/validate` | A dry run that persists nothing. An unknown node type is `PIPE_014`. An unreachable catalog answers `503` and never passes silently. |
| Deploy worker | The `validate` stage repeats the checks, refuses retired pins, applies the identity gates and checks trigger patterns and the rule quota. It reports the first error's own code, and falls back to `PIPE_VALIDATION_INVALID_GRAPH` or `PIPE_VALIDATION_INVALID_CONNECTIONS` when that error has none. |
| `fleet_revalidation` | Re-runs the full validation of every stored pipeline against the live catalog and reports the invalid ones. An unreachable catalog is reported as `catalog_unreachable` and no pipeline is called valid. |

**Structure.** A pipeline has at most 100 nodes and 200 edges. A trigger node has no incoming edge. The
graph has no cycle, which the validator checks with Kahn's algorithm. Each edge joins compatible data
types: `any` joins every type, and otherwise the types must match. An input marked required must be
connected, a handle may not exceed its maximum number of connections, and a handle that the node does not
declare is unknown.

**Aliases and references.** A node alias matches `[a-z0-9_]{1,32}` and is unique in the pipeline. A
reference `{{nodes.<alias>.output.*}}` or `{{prev.*}}` must be able to resolve. A reference to a node that
is not upstream of the reader is advisory.

**Node types and versions.** Every node type must exist in the catalog. A new placement of a deprecated
type is refused. A pin to a retired version is refused for existing instances as well, because such a
version calls an API that the platform does not serve. The message names the version, the replacement
and the reason. The retired versions are listed in `extensions/nodes/retired.yaml`.

The retired-pin check runs in three places:

- save and validate: `validate_no_retired_pins` reports one error per node type, and the deprecated-type
  check skips a version that has a `replaced_by` so a retired pin reports once;
- range resolution at create: when every version that a range admits is retired, the error is `PIPE_036`
  and not `PIPE_NODE_RANGE_UNRESOLVABLE`, while a range that admits the replacement resolves to it;
- deploy: `_refuse_retired_pins` reads the pinned version rows and fails the `validate` stage before
  anything is provisioned, which covers a pipeline saved before its version was retired.

**Version ranges.** A route resolves each node type's version range to one pinned version per type. A
range that no catalog version satisfies is `PIPE_NODE_RANGE_UNRESOLVABLE`, ranges of one type that
conflict are `PIPE_NODE_RANGE_MIXED`, and a malformed range is `PIPE_NODE_RANGE_INVALID`.

**Flow rules.** The compiler can honour only some shapes, so the validator refuses the rest.

- A conditional branch has its mandatory default or branch handle connected and has unique branch labels.
- A join policy, a continue-after-failure mode and a failure output must be ones the compiler can route.
  Failure-output checks apply to new or edited edges only.
- Parallel steps that a branching pipeline cannot order, and a routing outcome wired to more than one
  step, are refused.
- A Fail Execution step may not strand later steps.
- A link may start only from an output port whose `fires_when` condition holds for the step's settings.
  Exclusive outcomes are exempt.
- A Transform expression must parse and may not call a blocked function.
- A lane writer (`update-asset-metadata`, segments grain, with `itemsSourcePath`) that has more than one
  upstream step must have exactly one of them as its primary source. The writer reads its rows from the
  primary source's output, so without that the rows came from whichever step sorted first. Several edges
  from one step count as one source.
- A Delay until a date and time must be readable.
- A sub-pipeline composition may not form a cycle and each child must resolve.
- A human-review output must match the node's Wait for Completion mode.

**Settings.** A node's configuration is checked against the catalog's config schema on create, update and
validate, for every node. Each step's own settings, such as retry and compute, are checked against bounds.
A manual trigger's `trigger_form[]` declaration is checked at save: names are unique and non-empty, the
type is known, each field has a label, `select` and `multiselect` fields have `options[]`, and a default
is valid for its field. The check covers only nodes whose `category` is `trigger`.

**Prompt bindings.** A node that runs a prompt maps slots to values. The Prompt Service judges the
binding. A prompt that does not exist or is archived in the tenant is refused, so is a slot that the node
maps and the prompt does not declare, and so is a slot that the prompt requires and the node never maps.

**Identity gates.** The deploy worker refuses a pipeline whose identity settings the deployment does not
allow. `review_mode` must be `required`, `confidence` or `off`. The modes `confidence` and `off` name people
without a human review, so they need the deployment setting `faces.unattended_identities`. `identity_auto_accept`
must be a number from 95.0 to 100.0. The refusal carries one of the `PIPE_IDENTITY_*` codes in the Errors
table.

**Triggers.**

- `validate_event_pattern` checks a user-supplied EventBridge pattern. It accepts `$or` as an array of at
  least two non-empty pattern objects, each validated like the level that holds it, and it accepts JSON
  booleans and null as exact-match values.
- The deploy worker refuses a pipeline whose trigger listens to a fact that its own body writes
  (`PIPE_SELF_LOOP`). The listened facts are metadata namespaces and representation purposes. A templated
  value cannot be compared and is skipped, and a trigger without a filter listens to every value.
- A pipeline that listens to a metadata namespace that the tenant governs gets the advisory
  `PIPE_GOVERNED_NAMESPACE`.
- The deploy worker counts the rules on the bus and refuses a deploy that would exceed the rule quota
  (`PIPE_RULE_QUOTA`).

## Interfaces

| Route | Behaviour |
|---|---|
| `POST /pipelines/validate` | Runs the checks and returns the errors. Needs `pipelines:read`. |

## Errors

| Code | Meaning |
|---|---|
| `PIPE_001` | A trigger node has an incoming edge. |
| `PIPE_003` | The pipeline name is already in use in the tenant. |
| `PIPE_004` | The pipeline name is invalid. |
| `PIPE_005` | The pipeline has too many nodes or edges. |
| `PIPE_006` | The graph has a cycle. |
| `PIPE_007` | The two ends of an edge have incompatible data types. |
| `PIPE_008` | An event pattern is invalid. |
| `PIPE_009` | A required input is not connected. |
| `PIPE_010` | A handle has too many connections. |
| `PIPE_011` | A connection names an unknown handle. |
| `PIPE_012` | A conditional branch lacks its default or branch connection. |
| `PIPE_013` | A conditional branch repeats a label or id. |
| `PIPE_014` | The node type is not in the catalog. |
| `PIPE_015` | A new placement of a deprecated node type. |
| `PIPE_016` | A sub-pipeline cycle or an unresolvable child. |
| `PIPE_017` | Two nodes share an alias. |
| `PIPE_018` | A human-review output does not match its wait mode, or a bound prompt does not exist. |
| `PIPE_019` | A node maps a slot that the prompt does not declare. |
| `PIPE_020` | A prompt requires a slot that the node does not map. |
| `PIPE_023` | A node alias is outside `[a-z0-9_]{1,32}`. |
| `PIPE_024` | A `{{nodes.*}}` or `{{prev.*}}` reference can never resolve. |
| `PIPE_025` | A reference to a node that is not upstream of the reader (advisory). |
| `PIPE_026` | A Delay until value cannot be read. |
| `PIPE_027` | A join policy the compiler cannot honour. |
| `PIPE_028` | A Transform expression does not parse or calls a blocked function. |
| `PIPE_029` | A continue-after-failure setting the compiler cannot honour. |
| `PIPE_031` | A failure output the compiler cannot route. |
| `PIPE_032` | Parallel steps that cannot be ordered, or an outcome wired to more than one step. |
| `PIPE_033` | A Fail Execution step placed where it strands later steps. |
| `PIPE_034` | A manual trigger's `trigger_form[]` declaration is malformed. |
| `PIPE_035` | A node setting that the catalog config schema refuses. |
| `PIPE_036` | A node pinned to a retired version. |
| `PIPE_037` | A step setting outside its bounds. |
| `PIPE_039` | A link from an output port that does not fire for the step's settings. |
| `PIPE_052` | A lane writer with an `itemsSourcePath` has several upstream steps and not exactly one primary source. |
| `PIPE_VALIDATION_FAILED` | The `400` code of a save or validate call. The individual codes are in `details`. |
| `PIPE_VALIDATION_INVALID_GRAPH`, `PIPE_VALIDATION_INVALID_CONNECTIONS` | Deploy fallback codes for a graph or connection error that has no code of its own. |
| `PIPE_IDENTITY_REVIEW_MODE_INVALID` | `review_mode` is not `required`, `confidence` or `off`. |
| `PIPE_IDENTITY_UNATTENDED_FORBIDDEN` | `review_mode` is `confidence` or `off` and the deployment sets `faces.unattended_identities` to false. |
| `PIPE_IDENTITY_AUTO_ACCEPT_INVALID` | `identity_auto_accept` is not a number, or lies outside 95.0 to 100.0. |
| `PIPE_MIXED_NODE_VERSIONS` | One node type is used at two versions in one pipeline (deploy). |
| `PIPE_NODE_DEF_MISSING` | The deploy worker has no node definition for a node type. |
| `PIPE_MAP_VALIDATION` | A map step's configuration is invalid (deploy). |
| `PIPE_HYDRATE` | A stored pipeline row cannot be read; reported by `fleet_revalidation`. |
| `PIPE_SELF_LOOP` | A trigger listens to a fact that the pipeline's body writes. |
| `PIPE_GOVERNED_NAMESPACE` | A trigger listens to a governed metadata namespace (advisory). |
| `PIPE_NODE_RANGE_UNRESOLVABLE`, `PIPE_NODE_RANGE_MIXED`, `PIPE_NODE_RANGE_INVALID` | A node version range cannot be resolved to one version. |

Both the human-review rule and the missing-prompt rule use `PIPE_018`, so a client cannot tell the two
apart by code.

## Limits

| Limit | Value |
|---|---|
| Nodes | 100 |
| Edges | 200 |
| Node alias | 1 to 32 characters of `[a-z0-9_]` |
| Pipeline name | 1 to 128 characters |

## Related

- [Authoring](authoring.md)
- [Deployment](deployment.md)
- [Nodes](../nodes/overview.md)
