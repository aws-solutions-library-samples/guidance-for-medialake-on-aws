---
type: Domain Topic
title: Models runtime control plane
description: How self-hosted runtime models are installed, upgraded and removed, the sources,
  drivers and serving profiles they use, the Hugging Face import flow and the API routes of
  the control plane.
status: draft
owners:
- media-platform
sources:
- id: runtime-api-handler
  title: backend/src/models/runtime/api/handler.py
  resource: ../../../backend/src/models/runtime/api/handler.py
- id: runtime-service
  title: backend/src/models/runtime/api/service.py
  resource: ../../../backend/src/models/runtime/api/service.py
- id: runtime-installation-routes
  title: backend/src/models/runtime/api/routes/installations.py
  resource: ../../../backend/src/models/runtime/api/routes/installations.py
- id: runtime-preflight-routes
  title: backend/src/models/runtime/api/routes/preflights.py
  resource: ../../../backend/src/models/runtime/api/routes/preflights.py
- id: runtime-requests
  title: backend/src/models/runtime/api/requests.py
  resource: ../../../backend/src/models/runtime/api/requests.py
- id: runtime-manifest
  title: backend/src/models/runtime/manifest.py
  resource: ../../../backend/src/models/runtime/manifest.py
- id: runtime-driver-registry
  title: backend/src/models/runtime/driver_registry.py
  resource: ../../../backend/src/models/runtime/driver_registry.py
- id: runtime-hub-package
  title: backend/src/models/runtime/hub_package.py
  resource: ../../../backend/src/models/runtime/hub_package.py
- id: runtime-hub-catalog
  title: backend/src/models/runtime/hub_catalog.py
  resource: ../../../backend/src/models/runtime/hub_catalog.py
- id: runtime-preflight-state
  title: backend/src/models/runtime/state/preflight.py
  resource: ../../../backend/src/models/runtime/state/preflight.py
- id: runtime-platform-binding
  title: backend/src/models/runtime/state/platform_binding.py
  resource: ../../../backend/src/models/runtime/state/platform_binding.py
- id: runtime-errors
  title: backend/src/models/runtime/errors.py
  resource: ../../../backend/src/models/runtime/errors.py
- id: driver-registry-yaml
  title: extensions/model-runtime-drivers/registry.yaml
  resource: ../../../extensions/model-runtime-drivers/registry.yaml
- id: hf-catalog-yaml
  title: extensions/models/huggingface-catalog.yaml
  resource: ../../../extensions/models/huggingface-catalog.yaml
- id: model-runtime-stack
  title: infra/stacks/model_runtime_stack.py
  resource: ../../../infra/stacks/model_runtime_stack.py
---

# Models runtime control plane

## Overview

A runtime model is a model that runs in the deployment's own account instead of at a third-party
provider. An installation of a runtime model is a record in the runtime table
(`{prefix}-{env}-models-runtime`) that the Python control plane under
`backend/src/models/runtime/` manages. The control plane has one API Lambda, `modelctl-api`,
mounted at `/models/runtime`, and a set of workers and state machines described on
[Runtime model operations](runtime-operations.md).

Every install, upgrade and uninstall is an explicit action of an administrator that follows a
preview. Two exceptions run on a schedule: the reconcile run that repairs drift, and the
platform-bound models described below.

## Rules and behaviour

### Sources

An installation has one source, written as a source key (`SourceKind` is `package` or `hf`).

| Source | Description |
|---|---|
| Package | A shipped package at `extensions/models/{modelId}/{version}/manifest.yaml`. A package declares what the model is (capability, license, pinned source), its variants, the trusted drivers it is compatible with in preference order, one image source per image contract and architecture, every weight and artifact pin, and the reviewed serving code. The manifest is validated in two passes: shape (every pin present, no unpinned image or revision, no file without a SHA-256, no disallowed license, no `driver_code`, `capabilities` or `schema` key) and then each driver reference against the trusted registry. |
| Hugging Face | A Hub repository pinned to a commit. It installs from a reviewed catalog entry in `extensions/models/huggingface-catalog.yaml`, or, when `models.huggingface.admin_import` is `true`, from an administrator import that is marked `unreviewed`. A Hub model has no hand-written manifest. Its package is generated from the preflight's redacted vetting result and a code-owned serving profile. The version of a Hub installation is its full commit. |

A package that declares a `platform_binding` of `search-intent-router` is valid for exactly one
source (`package:qwen25-05b-search-intent#default`) and one placement (strategy `single`, one member
at `home` on `lambda-container`). A Hub import cannot declare a binding. Any other use is refused
with `PLATFORM_BINDING_REFUSED`. A schedule every 30 minutes (`{"action": "ensure_platform_models"}`
on `modelctl-api`) installs and upgrades the platform-bound models, because the search domain
depends on the intent router.

### Drivers and profiles

A driver is the only code that turns a deployment into platform resources. A driver implements
an invocation adapter (`submit`, `check`, `fetch`), a cleanup adapter and a quota and cost adapter.
The trusted registry `extensions/model-runtime-drivers/registry.yaml` lists the drivers and an
acceptance state for each: `future` (nothing may reference it, and a reference is
`DRIVER_NOT_ACCEPTED`), `planned`, `experimental` (installable only in a nonprod deployment that
names it in `models.runtime.experimental_drivers`) and `accepted`.

| Driver | Acceptance | Hosts |
|---|---|---|
| `sagemaker-async` | accepted | Scale-to-zero SageMaker asynchronous endpoints. |
| `lambda-container` | accepted | Container-image Lambda functions. |
| `sagemaker-serverless` | future | Not installable. |

Only these two driver packages may call the SageMaker, Application Auto Scaling and CloudWatch
creation APIs or Lambda `CreateFunction`, and each registers every resource it creates before it
creates it. A code-owned capability policy maps each serving profile class to the capabilities a
driver must declare, and a mismatch is `DRIVER_CAPABILITY_REFUSED`.

A Hub import uses a serving profile that is owned by code:

| Profile | Driver | Use |
|---|---|---|
| `diffusers-async` | `sagemaker-async` | Text to image and image to image on the `hf-diffusers-serving` image. Instance types `ml.g6.2xlarge` and `ml.g6e.xlarge`, chosen by fit. |
| `tei-async` | `sagemaker-async` | Text embedding on CPU instances. |
| `vllm-async` | `sagemaker-async` | Chat on a self-hosted language model. |
| `sam-async` | `sagemaker-async` | Instance segmentation. |
| `onnx-asr-lambda` | `lambda-container` | Speech recognition. |
| `onnx-vision-lambda` | `lambda-container` | Image classification and detection. |

A preview refuses an instance type that the Region does not offer with
`INSTANCE_TYPE_UNAVAILABLE`, and it states the on-demand hourly rate of the instance.

### Hugging Face import

A Hub install has two steps.

1. `POST` `/models/runtime/preflights` starts the `modelctl-preflight` state machine. Its staging
   build, which runs in `VET_ONLY` mode, is the only component that calls the Hub. It vets the
   pinned files: license, weights in `safetensors`, ONNX or GGUF format only (pickle formats are
   refused), no repository code, allowlisted classes and fit to an instance.
   The preflight finalizer verifies that the build ran in the staging project
   as the run's own role, that the result describes exactly the requested repository, commit and
   profile, and, for a catalog entry, that the file list and hashes equal the reviewed entry. It
   then stores one immutable preflight with status `passed` or `refused`.
2. The install or upgrade names the passing preflight. The API consumes it exactly once before it
   creates anything.

A preflight is bound to everything that decided its result: the operation and target installation,
the source key, the commit, the profile, the variant, the catalog entry it was vetted against and
the rules version. A call whose inputs differ in any of these is refused with
`PREFLIGHT_MISMATCH` instead of being vetted again. A preflight expires one hour after creation
(`PREFLIGHT_EXPIRED`) and is kept for 7 days.

A gated repository needs the deployment's Hub import token, set with `PUT`
`/models/runtime/hub-token` and read with `GET` `/models/runtime/hub-token`. The token is held in a
secret and is never returned. A `TOKEN_CHECK` build records whether the token is `valid` or
`invalid`. A gated repository without a token fails with `GATED_NO_TOKEN`, and a token without
access fails with `GATED_ACCESS_DENIED`. The Hub catalog is read with `GET`
`/models/runtime/hub-catalog`. `openwiki/runbooks/runbook-hub-gated-models.md` describes the fix for
a gated refusal.

### Install and upgrade

```mermaid
flowchart LR
  P[Preview] --> C[Install or upgrade call]
  C --> R[Rollout running]
  C --> B[modelctl-build per ArtifactSet]
  B --> F[Build finalizer]
  F --> D[deploy_model worker]
  D --> Dep[Deployments ready]
```

The diagram shows the sequence from a preview to a ready deployment.

1. **Preview.** `POST` `/models/runtime/placement-previews` evaluates a proposal without side
   effects and stores an immutable preview, valid for one hour. The preview is bound to its
   operation and inputs, the model's version token and policy version, and the record versions of
   every location it read. Each member is first admitted (the registry acceptance state, the
   package's driver, image key and profile), then the placement gate runs, then the driver's own
   `validate`. A refusal is recorded on a `refused` preview and is not raised. The operations are
   `install`, `upgrade`, `add-deployment`, `remove-deployment`, `placement-change` and `failover`.
2. **Confirmation.** `POST` `/models/runtime/install` and `POST` `/models/runtime/{installationId}/upgrade`
   consume the preview in one transaction, write a `REQUEST#` record and create the rollout in
   status `running` with everything it executes. A call without a valid preview fails with
   `PREVIEW_NOT_FOUND`, `PREVIEW_EXPIRED`, `PREVIEW_CONSUMED`, `PREVIEW_MISMATCH` or
   `PREVIEW_STALE`. A call that would exceed the budget needs `acknowledgeBudgetBreach` and is
   otherwise refused with `BUDGET_EXCEEDED` or `BUDGET_ACK_REQUIRED`.
3. **Build.** One `modelctl-build` execution starts per ArtifactSet. The deployments stay in
   `waiting_for_artifacts`, with a state deadline of 15 minutes after creation that the reconcile
   run uses to find a stalled build.
4. **Deploy.** The build finalizer hands each deployment of the request to `deploy_model`, which
   provisions it through the driver.
5. **Availability.** An installation appears once in the catalog under the `internal` provider,
   keyed by a provider model id that upgrades and new deployments do not change. The catalog sync
   runs when a deployment reaches `ready`, `failed`, `removed` or `draining`.

Every mutation requires an `Idempotency-Key` header and answers 202 once its state change has
committed and the command has reached `deploy_model`. A replay with the same key and payload
returns the stored result, emits no audit event and sends the hand-off again. A replay with a
different payload fails with `IDEMPOTENCY_KEY_REUSED`. Every first-time mutation emits one
`PLATFORM` audit event with the user as actor, and the location, driver, installation and
deployment ids. Responses are explicit projections: no ARN, role, external id, bucket policy,
driver configuration or physical name leaves the table.

### Model requirements of an import

`POST /models/runtime/requirements` answers, for up to 50 models in one call, what it takes to
have an installation of each `modelId` inside its `versionRange`, and starts that work unless
`dryRun` is set. It accepts the Templates Service only, signed on behalf of the importing user
(route capability `templates:import`); a person's token, even a platform administrator's, is
refused. It uses the same preview, install and upgrade calls a person does, so every check and
audit event applies, and the audit names the importing user.

| Installation | Importer | With `platform.models:manage` |
|---|---|---|
| Ready, in range | `met` | `met` |
| Installing or upgrading | `pending` | `pending` |
| Removing, degraded or unavailable | `waiting` | `waiting` |
| Ready, out of range, a shipped release in range | `admin_required` | `upgrade` |
| None, the package has `lambda-container` | `install` on that driver | `install` on that driver |
| None, the package has no `lambda-container` | `admin_required` | `install` on its first driver |
| No shipped release in range | `unavailable` | `unavailable` |

The placement is one member at `home`. A refused placement preview is `refused`. A met or pending
requirement writes nothing, and the install it starts carries its own key.

### Invocation of a runtime model

A call that names an `internal` provider model resolves the installation's deployments, chooses
one with the route chooser described on [Policy and routing](policy-and-routing.md), and writes
the routing decision to the job item before the call. A driver reports `submit` as `accepted`,
`not_accepted` or `ambiguous`, and only `not_accepted` allows another decision. For a deployment
in a satellite location, the `models-transfer-broker` Lambda copies the one job input into the
location's input bucket. Its role is the only principal in home that the location's
`modelctl-io` bucket and key accept for job inputs, and it reads only the staging prefix
`modelctl-transfer/`.

### Speech transcription model

The shipped package `moss-transcribe-diarize-0-9b` (`extensions/models/moss-transcribe-diarize-0-9b/1.0.0/manifest.yaml`)
is an internal model on the `internal-sagemaker` transport. It serves `audio-transcribe` from a
scale-to-zero asynchronous endpoint, so the call is async-only and a synchronous call is refused
with 422. The manifest sets `max_single_pass_seconds` to 1,800: the model transcribes up to that
length in one pass, and a longer asset is windowed and stitched by the pipelines that use it. The
serving image writes a `speech-transcript.v1` document (`contracts/speech-transcript/speech-transcript.schema.json`).
Its `incomplete_reason` separates `token_budget_exhausted`, where the budget cut generation off,
from `early_stop`, where the model ended generation under budget with a substantial part of the
region untranscribed. The serving profile's `scale_in_idle_minutes` adds an idle drain alongside
target tracking, and the manifest sets it to 5 minutes.

### Administration interface

The web application has the page AI models, Self-hosted. It lists installed models, with
upgrade, delete version and uninstall, and the Hugging Face catalog, with a trust filter, install
with the vetting results, and the instance type with its hourly rate.

## Interfaces

All routes require `platform.models:read` for reads and `platform.models:manage` for mutations.
Location routes use `platform.locations:read` and `platform.locations:manage`.

| Route | Purpose |
|---|---|
| `GET` `/models/runtime`, `/models/runtime/{installationId}`, `/models/runtime/matrix` | List installations, read one, read the location matrix. |
| `GET` `/models/runtime/drivers`, `/models/runtime/packages`, `/models/runtime/hub-catalog` | Registry, shipped packages and the Hub catalog. |
| `POST` `/models/runtime/placement-previews`, `GET` `/models/runtime/placement-previews/{previewId}` | Create and read previews. |
| `POST` `/models/runtime/preflights`, `GET` `/models/runtime/preflights/{preflightId}` | Hub vetting. |
| `PUT`, `GET` `/models/runtime/hub-token` | The Hub import token. |
| `POST` `/models/runtime/install`, `/models/runtime/{installationId}/upgrade`, `/retry`, `/failover` | Confirming mutations. |
| `PUT` `/models/runtime/{installationId}/placement` | Change the placement policy. |
| `GET`, `POST` `.../plans/{planId}`, `.../plans/{planId}/confirm`, `.../plans/{planId}/reject` | A placement plan that needs confirmation. |
| `POST` `.../deployments`, `DELETE` `.../deployments/{deploymentId}`, `POST` `.../deployments/{deploymentId}/abandon`, `/reconcile` | Deployment changes. |
| `GET` `.../deployments/{deploymentId}`, `.../rollouts/{rolloutId}` | Read a deployment or rollout. |
| `POST` `.../rollouts/{rolloutId}/abort`, `/retry` | Control a rollout. |
| `DELETE` `.../versions/{version}`, `DELETE` `/models/runtime/{installationId}` | Delete a version, uninstall. |
| `GET`, `POST`, `PATCH`, `DELETE` `/models/runtime/locations...` | Locations. See [Runtime model operations](runtime-operations.md). |

## Errors

The control plane has a closed set of stable error codes. The main families are:

| Family | Codes |
|---|---|
| Package and manifest | `MANIFEST_INVALID`, `MANIFEST_FORBIDDEN_KEY`, `IMAGE_UNPINNED`, `REVISION_UNPINNED`, `LICENSE_DISALLOWED`, `PLATFORM_BINDING_REFUSED` |
| Drivers | `DRIVER_UNKNOWN`, `DRIVER_NOT_ACCEPTED`, `DRIVER_VERSION_UNSATISFIED`, `DRIVER_CONFIG_INVALID`, `IMAGE_CONTRACT_MISMATCH`, `DRIVER_CAPABILITY_REFUSED`, `REGISTRY_INVALID` |
| Naming and source | `NAME_TOO_LONG`, `NAME_INVALID`, `NAME_CONFLICT`, `SOURCE_CONFLICT`, `SOURCE_KEY_INVALID` |
| Placement | `PLACEMENT_UNSUPPORTED`, `PLACEMENT_INVALID`, `DATA_RESIDENCY_REFUSED`, `MIN_READY_VIOLATION`, `FAILOVER_UNSUPPORTED`, `LATENCY_CONSTRAINT_VIOLATED`, `COST_CONSTRAINT_VIOLATED`, `BUDGET_EXCEEDED`, `BUDGET_ACK_REQUIRED`, `INSTANCE_TYPE_UNAVAILABLE`, `INSTANCE_NOT_ALLOWED`, `QUOTA_EXCEEDED` |
| Preview, plan and preflight | `PREVIEW_EXPIRED`, `PREVIEW_NOT_FOUND`, `PREVIEW_STALE`, `PREVIEW_MISMATCH`, `PREVIEW_CONSUMED`, `PLAN_STALE`, `PLAN_EXPIRED`, `PREFLIGHT_NOT_FOUND`, `PREFLIGHT_EXPIRED`, `PREFLIGHT_NOT_PASSED`, `PREFLIGHT_MISMATCH`, `PREFLIGHT_CONSUMED`, `PREFLIGHT_REQUIRED`, `HUB_IMPORT_NOT_ALLOWED`, `HUB_TOKEN_INVALID`, `HUB_TOKEN_UNAVAILABLE` |
| State and concurrency | `STATE_CONFLICT`, `MODEL_LOCKED`, `RECORD_VERSION_CONFLICT`, `ROLLOUT_IN_PROGRESS`, `VERSION_IN_USE`, `VERSION_TOKEN_STALE`, `DEPLOYMENT_EXISTS`, `DEPLOYKEY_NOT_HELD`, `UNINSTALL_BLOCKED`, `IDEMPOTENCY_KEY_REUSED`, `TRANSACTION_TOO_LARGE`, `NOT_FOUND` |
| Execution | `PROVISION_FAILED`, `ARTIFACTS_FAILED`, `BUILD_FAILED`, `IMAGE_DIGEST_MISMATCH`, `BUNDLE_DIGEST_MISMATCH`, `ARTIFACT_CONFLICT`, `HASH_MISMATCH`, `IMAGE_REGISTRY_REFUSED`, `DLC_DIGEST_UNRESOLVED`, `RESOURCE_MISSING`, `CLEANUP_UNVERIFIED`, `CLEANUP_ABANDONED`, `DEADLINE_EXCEEDED`, `UPGRADE_ROLLED_BACK` |

Location, rollout abort and satellite codes are on [Runtime model operations](runtime-operations.md).

## Limits

| Limit | Value |
|---|---|
| Preview lifetime | 1 hour |
| Plan lifetime | 7 days |
| Preflight lifetime | 1 hour, retained 7 days |
| Placement members | at most 64 |
| Plan deadline | at most 24 hours (`PT24H`) |
| Hub token length | 1 to 256 characters |
| Reconcile interval | 15 minutes |
| Platform models schedule | 30 minutes |

## Related

- [Runtime model operations](runtime-operations.md)
- [Catalog](catalog.md)
- [Policy and routing](policy-and-routing.md)
- [Async jobs](async-jobs.md)
