---
type: Domain Topic
title: Templates hydration and the shipped library
description: How deploy-time hydration installs shipped content into tenants, which entries are selected, how the reconciliation sweep works, and how shipped content is kept consistent.
status: draft
owners:
- media-platform
sources:
- id: hydration-route
  title: backend/src/templates/api/routes/hydration.py
  resource: ../../../backend/src/templates/api/routes/hydration.py
- id: hydration-derivation
  title: infra/hydration.py
  resource: ../../../infra/hydration.py
- id: hydration-stack
  title: infra/stacks/pipeline_hydration_stack.py
  resource: ../../../infra/stacks/pipeline_hydration_stack.py
- id: seeder
  title: infra/constructs/domain/platform_template_seeder.py
  resource: ../../../infra/constructs/domain/platform_template_seeder.py
- id: sweep
  title: infra/custom_resources/instantiate_default_pipelines/sweep.py
  resource: ../../../infra/custom_resources/instantiate_default_pipelines/sweep.py
- id: templates-constants
  title: infra/constants/_services/templates.py
  resource: ../../../infra/constants/_services/templates.py
- id: unmaintained
  title: extensions/templates/unmaintained.yaml
  resource: ../../../extensions/templates/unmaintained.yaml
- id: authoring
  title: extensions/templates/AUTHORING.md
  resource: ../../../extensions/templates/AUTHORING.md
- id: yaml-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
---

# Templates hydration and the shipped library

## Overview

Hydration installs shipped content, such as the default pipelines, prompts, the starter skill pack and the
default entity views, into a tenant when a deployment is created or updated. It runs through the same
planner, leases, jobs and destination calls as a user install. The one difference is the actor: the work
runs as the deploy installer.

## Rules and behaviour

### What is hydrated

The shipped library is in `extensions/templates/`. Each version of a package or standalone resource has a
`manifest.yaml`, a `release.yaml` and, for a resource, a body. The set that every deployment hydrates is
derived from the manifests, not listed in code:

- A manifest with `spec.hydration.platform: true` is selected. It must also have `spec.hydration.auto:
  true`, which declares the version fit to hydrate with nobody present. A selected manifest without
  `auto` is an error at synth.
- The highest selected version of each entry is used.
- The result is split into four lists by kind: pipelines, prompts, starter packs (packages) and entity
  views. A selected kind that no hydration path consumes is kept as unrouted.
- An entry named in `extensions/templates/unmaintained.yaml` cannot be selected; selecting one is an
  error.

A deployment with `reframe.enabled: false` does not hydrate the reframe default pipelines
`social-reframe-pipeline`, `smart-crop-analyze-pipeline` and `batch-download-pipeline`. They stay in the
catalog.

Hydration entries run in this order: prompts, then pipelines, then starter packs, then entity views. The
order of the entity views is required: the Entities service refuses a view whose entity type is not yet in
its type catalog, and a package of entity-type schemas provides it. Dependencies between entries cannot be
expressed in a manifest, so the position in the list carries them.

### The deploy

The hydration stack does two things, in order:

1. The seeder publishes the whole shipped catalog from the repository into the `templates` table and
   registers each hydrated pipeline template. It skips every version of every entry listed as
   unmaintained, so a new deployment never offers them.
2. A custom resource calls `POST /templates/hydrate` through the shared API Gateway, signed as the
   registered `pipeline-hydration` service principal, once per entry and for the target tenant. The
   resource runs again when the bundle hash changes.

The stack depends on the Templates stack and on each stack that creates a destination's top-level API
resource: Pipelines (`/pipelines`), Prompts (`/prompts`), Nodes (`/nodes`), Agents (`/agents`, which serves
both the `agents` and `skills` destinations), Schema (`/schemas`) and Entities (`/entity-views`). It also
depends on the Assets and Search stacks and on the node build stack, so a destination route exists before
hydration calls it. A deploy-contract test derives the roots from the destination specifications and the
owners from the synthesized API Gateway resources, so a new destination cannot omit its edge.

### The hydrate route

`POST /templates/hydrate` accepts only the IAM service principal and needs `templates:admin`. It takes
`tenantId`, `plane` (`internal_template`, `package` or `resource`), `entryId`, `version` and `variables`. The
variables must not contain credentials. The target tenant, entry and variables are parameters of the call.

The route is the one place that builds the installer actor. The actor acts as one system installer user with the
permissions of the Templates service's capability ceiling, so its effective authority is that ceiling and nothing
more. The job it creates is an ordinary job in the tenant's history with `system_actor` set. A user who retries,
reactivates or rolls back a job made by the installer needs `templates:admin`.

The answer's `action` is one of:

| `action` | Meaning |
|---|---|
| `noop` | The entry is installed at the declared version and every resource is present. |
| `imported` | The entry was not installed. An install job was submitted. |
| `restored` | The entry is installed at the declared version and a resource is gone. An install job creates what is missing and adopts the rest. |
| `upgraded` | The entry is installed at an older version. An upgrade job was submitted. |
| `installed_newer` | The tenant runs a newer version. Nothing happens, because installations are never downgraded. |
| `retained_modified` | The upgrade would touch only resources the tenant modified. Nothing runs. |
| `blocked` | A shared resource cannot satisfy every consumer's range, or an unmanaged resource holds an identity. The blockers are returned and nothing runs. |

A job answer carries `202`; the others carry `200`.

For a destination with a scope selector, such as entity views, the route checks that the installed
resource still has a live pointer, because the removal events of platform-scope seeds name the partition and
not the installing tenant. A resource that is not live is marked removed and restored.

An install by hydration refuses an entry that would park, whether for a missing variable or a binding
(`TEMPLATE-004`), because nobody is present to resume it. It also refuses an entry whose plan needs a self-hosted
model (`TEMPLATE-004`), including a model that a pulled-in dependency declares, because installing a model takes
longer than the deploy waits for each entry. Publish refuses `hydration.auto` content that declares a model. An upgrade by hydration keeps the tenant's edit on every
conflicted resource (`keep_mine`), and an upgrade that adds variables the deploy does not supply is `TEMPLATE-004`.

### The reconciliation sweep

An EventBridge rule runs the sweep every 6 hours. It calls `POST /templates/hydrate` for every declared entry, so a
seed that was deleted or drifted between deploys is restored. The call is idempotent for a tenant, entry and
version, so verification and remediation are one call. The rule's input carries the entry list, generated at
synth from the same source the deploy uses.

The stack emits a failure-count metric on every run, with a value of 0 on a clean run. The alarm
`{prefix}-{env}-hydration-failures` fires when a period reports one or more failed entries, and treats missing data as
breaching, so a sweep that stops reporting also alarms. Its period equals the sweep interval.

### Shipped content rules

The shipped content is held to rules that tests and publish-time validation enforce:

- **Unmaintained entries.** `extensions/templates/unmaintained.yaml` names packages and the resources that only
  they carry. A listed entry stays in the repository with its tests, and no deployment publishes or hydrates it. A
  deployment that published one earlier keeps it, and an installation keeps working. A test computes the set of resources that only the listed packages carry and fails when the file drifts from
  it, when another template depends on or names an entry, or when a README lacks the notice.
- **Model lists.** The newest version of every shipped pipeline declares exactly the self-hosted models its nodes
  call, and the newest version of every package declares exactly the models of its pipelines. A test derives both
  sets from the nodes the pipelines pin.
- **Release floors.** Every maintained package names the newest shipped version of each resource it lists, and every
  pipeline template names the newest patch of each node it pins. `scripts/bump-node-deps.py --write --floors` raises
  the node floors. A template whose newest `release.yaml` has a `pin_reason` is held back from that script.
- **Installing together.** A test resolves every ordered pair of the newest maintained packages, and all of them into
  one tenant, against the real resolver. Packages that read an analysis WAV carry `analysis-audio-pipeline`, so
  installing several of them keeps one WAV producer. A pipeline is shared across installed packages: one copy per
  tenant, adopted when the installed version satisfies the next package's range.
- **References.** A prompt that a pipeline binds is referenced by `{{ref:<logical id>}}` and declared as a dependency
  with that `ref`. A test publishes the news persona suites and checks that every reference of the resolved body is
  planned at a lower level than its pipeline.
- **Optional upstream output.** A shipped body that reads an optional upstream output gives it a `?? null` default.
- **Other shipped-content tests.** Tests check that shipped bodies bind prompt aliases and presets that exist, that every
  model reference resolves, that shipped lane writes are installed, and that each non-major release honours SemVer.

## Errors

| Code | Status | Cause |
|---|---|---|
| `TEMPLATE-001`, `TEMPLATE-011`, `TEMPLATE-012`, `TEMPLATE-025` | 404, 409, 422, 409 | The entry is not visible or fails an environment gate. These are the checks of a user submit, see [Imports](imports.md). |
| `TEMPLATE-003` | 403 | A user called `POST /templates/hydrate`. |
| `TEMPLATE-004` | 400 | The entry would park, needs a self-hosted model, a variable is a credential, or an upgrade adds variables the deploy does not supply. |
| `TEMPLATE-033` | 409 | Resolution has blockers. Hydration reports them as `blocked` and does not raise. |

## Limits

| Limit | Value |
|---|---|
| Sweep interval | 6 hours |
| Entries per hydrate call | 1 |
| Timeout of the hydration function and of the sweep function | 10 minutes |

## Related

- [Installations](installations.md)
- [Imports](imports.md)
- [Publishing](publishing.md)
- [Overview](overview.md)
