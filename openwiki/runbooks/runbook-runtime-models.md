---
type: Runbook
title: Operating self-hosted runtime models
description: What to do when a runtime model alarm fires or an install, upgrade or cleanup goes wrong,
  how to rotate the Hugging Face tokens, how to remove a catalog entry, and how to roll a release back.
status: stable
generated:
  by: agent/kiro
  at: '2026-11-12T05:30:00+00:00'
verified:
- by: process:code-review
  at: '2026-11-12T05:30:00+00:00'
sources:
- id: dispatcher
  title: deploy_model dispatcher
  resource: ../../backend/src/models/runtime/workers/deploy_model/dispatcher.py
- id: reconcile
  title: deploy_model reconcile
  resource: ../../backend/src/models/runtime/workers/deploy_model/reconcile.py
- id: service
  title: runtime API service
  resource: ../../backend/src/models/runtime/api/service.py
- id: stack
  title: ModelRuntimeStack
  resource: ../../infra/stacks/model_runtime_stack.py
- id: hf-catalog
  title: huggingface-catalog.yaml
  resource: ../../extensions/models/huggingface-catalog.yaml
---

# Operating self-hosted runtime models

Self-hosted models are installations in the runtime table, each with one or more Deployments.
Models placed outside `home` have their own procedures in
[Operating runtime models across locations](runbook-runtime-model-locations.md). The `deploy_model` worker moves Deployments through their states, and a reconcile run
every 5 minutes checks them and publishes the gauges the alarms watch. Every alarm below goes to the
platform alarm topic and is named `{prefix}-{env}-modelctl-<alarm>`.

API routes are written without the `/v1` stage prefix the URL carries. They need `platform.models:manage` (reads need
`platform.models:read`). Every mutation needs an `Idempotency-Key` header; reuse the same key to
retry the same request.

To see one installation, its Deployments, error codes and Rollouts:

```bash
curl -s -H "Authorization: Bearer $TOKEN" "$API/v1/models/runtime/<installationId>" | jq
```

## Alarms

| Alarm | Fires when | Section |
|---|---|---|
| `capacity-wait-over-6h` | a Deployment has been `waiting_for_capacity` for over 6 hours | [Stuck waiting for capacity](#stuck-waiting-for-capacity) |
| `failed-over-1h` | a Deployment has been `failed` for over an hour | [An install failed](#an-install-failed) |
| `past-deadline` | a `queued`, `waiting_for_artifacts`, `provisioning`, `updating` or `draining` Deployment is past its deadline | [Past its deadline](#past-its-deadline) |
| `rollback-failed` | a Rollout is `rollback_failed` | [A rolled-back upgrade](#a-rolled-back-upgrade) |
| `resource-missing` | a `ready` Deployment's endpoint or function no longer exists | [An install failed](#an-install-failed) (code `RESOURCE_MISSING`) |
| `cleanup-pending` | a Deployment is `cleanup_pending` and may still be billing | [Cleanup pending](#cleanup-pending) |
| `orphans-found` | reconcile found a runtime-named resource with no table item | [Orphan reports](#orphan-reports) |
| `reconcile-liveness` | reconcile published no run for 30 minutes | [Reconcile stopped](#reconcile-stopped) |

The metrics are in the `MediaLake/ModelRuntime` namespace, dimension `service=models-runtime`.
`ModelInstallFailures` (by `code`, `driverId`, `locationId`) shows which error codes are failing.

## Stuck waiting for capacity

`waiting_for_capacity` means SageMaker (or Lambda) refused for lack of capacity. The Deployment is
never failed for this: it retries after 15 minutes, doubling each time up to 6 hours. The
`capacity-wait-over-6h` alarm means it has kept failing for six hours.

SageMaker itself reports `InsufficientInstanceCapacity` only after about an hour. The driver does
not wait for that: a `Creating` endpoint that has started no instance (no `CurrentInstanceCount`,
no log stream in `/aws/sagemaker/Endpoints/<name>`) after `capacity_launch_deadline_seconds`
(default 2400, 0 turns it off, set per profile) is deleted and the Deployment becomes
`waiting_for_capacity` with `no GPU capacity for <types> after N min`. Reconcile observes it every
5 minutes, so the stall shows 40 to 45 minutes after the create. The deadline is 40 minutes
because healthy creates on dev17 showed their first log stream up to 34 minutes in, when an
`InstancePools` create fell through to a later pool. From 2 minutes on, a still
`provisioning` Deployment reads `waiting for a machine since <time>, trying <types>`. Once an
instance has started the deadline never applies. Jobs sent meanwhile are parked; they fail with
`waiting_for_capacity` on their next attempt after the flip.

1. Read the installation and note the Deployment's `statusReason` and the instance type
   (`driverConfig.instance_types`).
2. Check the account's endpoint quota for that type in the region:
   `aws service-quotas list-service-quotas --service-code sagemaker --query "Quotas[?QuotaName=='<type> for endpoint usage']"`.
   A value of 0, or one the running endpoints already use, needs a quota increase, not a retry.
3. If the quota is enough, the region is short of that GPU. Either wait (retries continue) or retry
   now with `POST /models/runtime/{installationId}/retry` and body `{}` (or
   `{"deploymentId": "<id>"}`).
4. If it cannot be served, uninstall it (`DELETE /models/runtime/{installationId}`). A Hub model's
   instance type comes from its vetting fit and cannot be changed per install.

## An install failed

A `failed` Deployment carries an `errorCode` and a `statusReason`. The install Rollout closes
`aborted`.

| Code | Usual cause | What to do |
|---|---|---|
| `INSTANCE_TYPE_UNAVAILABLE` | the region does not offer the instance type for endpoints (refused at preview) | install in a region that offers it; a region such as eu-west-1 may have no `ml.g6e.xlarge` |
| `PROVISION_FAILED` | SageMaker or Lambda refused the endpoint, model or function | read `statusReason`; fix the cause, then retry |
| `BUILD_FAILED`, `HASH_MISMATCH` | the image build or weight staging failed, or a file did not match its SHA-256 | read the `modelctl-build` execution for the run; a hash mismatch means the upstream file changed, so do not retry until the catalog is fixed |
| `GATED_ACCESS_DENIED`, `HUB_TOKEN_UNAVAILABLE` | the Hub import token cannot read a gated model | [Granting access to a gated Hugging Face model](runbook-hub-gated-models.md) |
| `RESOURCE_MISSING` | a `ready` Deployment's resource was deleted outside Media Lake | retry to recreate it, or uninstall |

Retry with `POST .../{installationId}/retry` (body `{}`); it is refused while an upgrade Rollout is
open or a Rollout is `rollback_failed`. Uninstall removes everything the items recorded.

## Past its deadline

Each in-flight state has a deadline: the artifact build wait, the provisioning timeout (which
scales with the model's size) or the drain window. When one passes, the next reconcile run acts on
it: it follows the artifact's outcome, observes the endpoint and either moves it on or fails it, or
continues the drain. `past-deadline` therefore clears within a run or two. If it stays on, reconcile
is not acting: check `reconcile-liveness` and the `deploy-model` function's errors and logs, then
retry or uninstall as for a failed install.

## A rolled-back upgrade

An upgrade that fails on a Deployment rolls that Deployment back to the previous version, which
keeps serving. The Rollout records the error code. To try again, fix the cause and start a new
upgrade preview; for a Hub model this means a new upgrade preflight.

`rollback_failed` means the rollback itself failed, so members may serve different versions.
Retry the rollback with `POST /models/runtime/<installationId>/rollouts/<rolloutId>/retry` once the
cause is fixed; until it closes, new rollouts and placement changes are refused with
`ROLLOUT_IN_PROGRESS`. See [Rollout abort and rollback_failed](runbook-runtime-model-locations.md#rollout-abort-and-rollback_failed).

## Cleanup pending

`cleanup_pending` means an uninstall or a replaced version could not delete a resource, which may
still be billing. Reconcile retries the delete after an hour, then every 6 hours. Read the
Deployment's `statusReason` and `physicalNames`, check the resource in the console and fix what
blocked the delete (usually a permission or a resource in use); the next retry then finishes it.

## Orphan reports

Reconcile lists resources named `{prefix}-{env}-model-*` and reports each one with no table item as a
`ModelOrphanFound` audit event and a warning log with its `physical_name`. **It never deletes them.**
Automatic deletion (`models.runtime.reconcile_delete_orphans`) is not implemented in this release.

To review one:

1. Confirm it is ours: its tags must include this deployment's ownership tags and a CloudFormation
   or runtime tag naming this environment. A resource without them is not Media Lake's; leave it.
2. Confirm no installation refers to it: `GET /models/runtime` and search for the name in each
   Deployment's `physicalNames`.
3. If both hold, it is left over from an uninstall that did not finish (often after a destroyed
   table). Delete it by hand, endpoint first, then its endpoint config and model:
   `aws sagemaker delete-endpoint --endpoint-name <name>`, then
   `delete-endpoint-config` and `delete-model` with the names its endpoint config listed.

## Reconcile stopped

`reconcile-liveness` fires when no reconcile run published `ReconcileRuns` for two 5-minute
periods. Check that the `{prefix}-{env}-modelctl-reconcile` EventBridge rule is enabled and that the
`deploy-model` function is not failing (its `-errors` alarm and logs). Run one by hand with
`aws lambda invoke --function-name {prefix}-{env}-modelctl-deploy-model --payload '{"action":"reconcile"}' --cli-binary-format raw-in-base64-out out.json`;
the answer counts what it did and any `errors`.

## Rotating the inference token

The Hugging Face **inference token** (Inference Providers) is the API key of the Hugging Face
integration, used only by the Models Service.

1. On huggingface.co, create a fine-grained token with "Make calls to Inference Providers" and
   nothing else.
2. In Media Lake, Workflows → Library → Integrations (`/workflows/integrations`), open the Hugging
   Face integration and replace the API key.
3. Open AI models → Providers → Hugging Face; the card's token check must show the new token as
   valid. Run one image job.
4. Revoke the old token on huggingface.co.

## Rotating the Hub import token

The **Hub import token** is a deployment secret that only the staging build reads, to download gated
repositories. It must be read-only: fine-grained, with "Read access to contents of all public gated
repos you can access" and no write, inference or repository permissions.

1. Create the new token on huggingface.co with only that permission, from an account that accepted
   the gated models' terms.
2. `PUT /models/runtime/hub-token` with `{"token": "hf_..."}`. The value is never returned or
   logged.
3. Poll `GET /models/runtime/hub-token` until `status` is `valid`. `invalid` lists the
   `forbiddenPermissions` to remove, or says the token cannot read gated repositories.
4. Revoke the old token on huggingface.co. Installed models are unaffected: the token is used only
   while staging.

## Removing a catalog entry

A catalog `import:` entry is removed or downgraded only through a reviewed pull request (`extensions/models/huggingface-catalog.yaml`
and its snapshot under `extensions/models/hub-snapshots/`), checked by gate G22.

- New installs of that repository are then refused at preflight (`HUB_IMPORT_NOT_ALLOWED`, unless
  admin import is enabled, in which case it installs as `unreviewed`).
- **Installed models are unaffected**: they keep serving their pinned commit, and nothing is
  uninstalled automatically. An admin decides, per installation, to keep it, uninstall it, or
  upgrade it when the entry is replaced by a newer reviewed commit.
- Tell the platform admins which installations use it: `GET /models/runtime` and look for
  `sourceKey` `hf:<repo>#<variant>`.

## Release rollback

There is no in-place downgrade. To roll a release back:

1. Uninstall every runtime model you can (`DELETE /models/runtime/{installationId}` for each) and wait until
   each one's status is `removed`, so no endpoint is left behind.
2. Destroy the deployment, then deploy the previous release.
3. Reinstall the models you need explicitly, through the Self-hosted tab or the API. Nothing installs
   by itself, including after a template import that lists `model_requirements`.
4. If a destroyed deployment left endpoints behind, the new deployment's reconcile reports them as
   orphans; clear them as described in [Orphan reports](#orphan-reports).
