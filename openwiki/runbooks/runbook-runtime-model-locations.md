---
type: Runbook
title: Operating runtime models across locations
description: Multi-location procedures for self-hosted runtime models. Covers cleanup in a satellite
  location, the cleanup_abandoned break-glass and its reconciliation, forced decommission, trust
  repair after a recreated home role, signing keys, failed replicas, rollout abort and
  rollback_failed, manual failover, location-set plans, and what a home outage does.
status: stable
generated:
  by: agent/kiro
  at: '2026-11-16T21:30:00+00:00'
verified:
- by: process:code-review
  at: '2026-11-16T21:30:00+00:00'
sources:
- id: dispatcher
  title: deploy_model dispatcher
  resource: ../../backend/src/models/runtime/workers/deploy_model/dispatcher.py
- id: service
  title: runtime API service
  resource: ../../backend/src/models/runtime/api/service.py
- id: locations-flow
  title: location worker flow
  resource: ../../backend/src/models/runtime/workers/locations/flow.py
- id: agent
  title: location agent
  resource: ../../backend/src/models/runtime/location_code/modelctl_agent/handler.py
- id: runtime-table
  title: runtime table adapter
  resource: ../../backend/src/models/runtime/infra/runtime_table.py
---

# Operating runtime models across locations

This runbook covers what changes when a model runs outside `home`, in a satellite location reached
through its agent and gateway. [Operating self-hosted runtime models](runbook-runtime-models.md)
covers the single-location procedures (alarms, capacity, failed installs, tokens, catalog entries).

Routes are written without the `/v1` stage prefix. Model routes need `platform.models:manage`, and
location routes need `platform.locations:manage`. Every mutation needs an `Idempotency-Key`; reuse
the same key to retry the same request. Placement changes are previewed first
(`POST /models/runtime/placement-previews`), and the one mutating call that names the `previewId` is
the confirmation. The Self-hosted models page has a **Placement** panel per model that runs the same
calls.

## Cleanup pending in a satellite location

A Deployment outside home is deleted by that location's agent. The agent deletes it, probes every
registry row, and reports `ModelCleanupVerified` only when nothing is left. Until then the
Deployment is `cleanup_pending`. It keeps its `DEPLOYKEY`, so the same member cannot be added on top
of a partial deletion. Reconcile retries after an hour, then every 6 hours.

1. Read the Deployment (`GET /models/runtime/<installationId>/deployments/<deploymentId>`):
   `statusReason`, `physicalNames` and `registryRefs` name what is left.
2. If the agent is unreachable, the location is usually `degraded` too. Fix the location first (see
   [Trust repair](#trust-repair-after-a-recreated-home-role)). An unreachable agent never counts as
   a deletion.
3. Otherwise open the console in the location's account and region, fix what blocks the delete
   (a resource in use, a permission), and wait for the next retry.

## cleanup_abandoned: the break-glass

Use this only when a leftover resource cannot be removed now and the retries should stop, for
example when it is under a legal hold or a support case. The Deployment stays visible and keeps
blocking:

- its `DEPLOYKEY`, so the same (location, profile, driver) member cannot be re-added;
- the installation's source uniqueness, so the model cannot be installed a second time;
- its location's satellite attachment, so the location cannot be decommissioned.

**Who:** a platform administrator with `platform.models:manage`. **Evidence:** a ticket or case
reference, and a reason of at least 20 characters saying what is left and why it stays. Both are
written to the Deployment's `statusReason` and to the `ModelCleanupAbandoned` audit event.

```bash
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: $(uuidgen)" \
  -H "Content-Type: application/json" \
  -d '{"reason": "Endpoint config under AWS support case; deletion refused", "evidence": "CASE-123"}' \
  "$API/v1/models/runtime/<installationId>/deployments/<deploymentId>/abandon"
```

Only a `cleanup_pending` Deployment can be abandoned; anything else is `409 STATE_CONFLICT`.

There are two exits, and both release the `DEPLOYKEY` only after nothing is left:

1. **A later verified cleanup.** Remove the resource by hand, then run the reconciliation below.
2. **An audited manual reconciliation.** It deletes again and re-runs every existence probe. When
   every probe finds nothing, the Deployment becomes `removed` and `ModelCleanupReconciled` is
   audited. When something is still found, it stays `cleanup_abandoned` and
   `ModelCleanupReconcileFailed` lists the remaining rows.

```bash
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: $(uuidgen)" \
  "$API/v1/models/runtime/<installationId>/deployments/<deploymentId>/reconcile"
```

## Decommissioning a location that still runs models

`DELETE /models/runtime/locations/<locationId>` is refused with `LOCATION_IN_USE` while any
Deployment uses the location. Remove the Deployments first, or add `?force=true`:

- each Model's placement drops its member there (`policyVersion` + 1, and one member left becomes
  `single`), and the worker drains, deletes and verifies each Deployment;
- the location goes `decommissioning`, and its foundation is deleted only after the agent reports
  an empty registry; a non-empty registry leaves it `cleanup_pending`;
- deleting the foundation removes the location's statements with it: the replicator trust and identity
  statements, the repository push statement and the broker grants.

`force` is still refused when a Deployment there is `cleanup_abandoned` (reconcile it first), when
it is its Model's only member (uninstall the model), or when its Model has an open Rollout (wait
for it or abort it). Nothing changes when any Model refuses.

## Trust repair after a recreated home role

The location's trust names home role ARNs, and IAM stores their unique principal IDs. If a home role
is recreated (for example by a home redeploy that replaced it), the location manager's assume calls
fail with `AccessDenied`. The location worker detects this on its next probe: the location goes
`degraded` with reason `TRUST_BROKEN`, the worker bumps `trust_epoch` and re-applies the foundation,
which rewrites the trust with the new principal. Probing then resumes.

If the location stays `TRUST_BROKEN`:

1. `GET /models/runtime/locations/<locationId>/health` shows the foundation phase and its reason.
2. A failing re-apply means the satellite's onboarding role no longer trusts home either. Re-run the
   satellite onboarding stack update in that account, then `POST /models/runtime/locations/<locationId>/probe`.

Accepted jobs in the location keep running meanwhile (see [Home outage](#home-outage)).

## Signing keys

Each location signs its status events with a KMS key, and home verifies them against the pinned
public-key fingerprint. Home stores several pins per location, so an overlap window is supported.
This release has no rotation command: the foundation creates one key, and replacing it in place is
not shipped.

- **Routine rotation:** not needed. KMS keeps the private key inside KMS, and the key policy allows
  `kms:Sign` only to the agent.
- **Suspected compromise:** disable the location (`PATCH … {"status": "disabled"}`, which stops new
  routing), force-decommission it, which unpins every fingerprint and schedules the key's deletion,
  then attach the satellite again, which creates and pins a new key. Events signed with an unpinned
  key are refused and audited at home.

## A failed replica

A satellite Deployment waits for its regional replica of the ArtifactSet. The replicator's
CodeBuild run copies the bundle and images into the location. A failed copy marks the replica
`failed`. The Deployment is then `failed` with the replica's error code, and `retry` restarts the
replica before provisioning again.

1. Read the replicator build's log (`{prefix}-{env}-modelctl-replicator`, the run is named on the
   replica) for the failing object or image.
2. Fix the cause, often a KMS or bucket grant in the location after a manual change, or a missing
   image tag. Then `POST /models/runtime/<installationId>/retry`.

Home rechecks a pending replica every 5 minutes.

## Rollout abort and rollback_failed

A Rollout runs its waves in order, and a wave with a bake time waits for it before the next one
starts. The Placement panel shows the current wave.

- **Abort** (`POST /models/runtime/<installationId>/rollouts/<rolloutId>/abort`, while `running` or
  `baking`): no later wave starts. An install or add under `keep-successful` keeps the ready
  members, and the ones that never started fail with `ROLLOUT_ABORTED` so `retry` can start them.
  Under `rollback-all` every Deployment it created is removed. An upgrade is upgraded back to the old
  version on every member it moved. A placement change skips its removals and restores the old
  policy.
- **rollback_failed** means a restore failed, so members may serve different versions. Nothing
  further happens automatically, and the Model is `degraded` or `unavailable`. While it is open, a
  new rollout, placement change, add-deployment and failover are refused with `ROLLOUT_IN_PROGRESS`.
  Fix the cause, then retry the rollback
  (`POST /models/runtime/<installationId>/rollouts/<rolloutId>/retry`). A successful retry closes it
  `rolled_back`. Removing a Deployment that Rollout touched, and uninstall, also stay allowed.

## Manual failover

For an `active-passive` model, promote a passive member that is `ready`:

1. Preview: `{"operation": "failover", "installationId": "…", "promoteLocationId": "<location>"}`.
   It is refused with `LOCATION_NOT_READY` when that Deployment is not ready, and with
   `FAILOVER_UNSUPPORTED` for any other strategy.
2. Confirm: `POST /models/runtime/<installationId>/failover` with `{previewId, promoteLocationId}`.

The roles swap in one transaction (`policyVersion` + 1) and no resource changes. Jobs already
accepted stay on the Deployment they were accepted by; the next routing decision uses the new
active member.

## Location-set plans

A model whose placement uses a selector with `followLocationSet: true` re-resolves when a location
is enabled, degraded, updated or decommissioned. A changed resolution becomes a pending plan
(`ModelPlacementPlanCreated`). It shows on the Placement panel and does nothing until confirmed. A
newer change supersedes it.

- `POST …/plans/<planId>/confirm` applies it when nothing it evaluated changed. Otherwise it returns
  `409 PLAN_STALE`, the plan is `superseded`, and a fresh one is evaluated.
- `POST …/plans/<planId>/reject` drops it. A plan not confirmed within 7 days reads `expired`.

## Home teardown

Before destroying the home `ModelRuntimeStack`, tear down every model and location:

```bash
python3 scripts/model_runtime/teardown_runtime_models.py \
  --profile <profile> --region <region> --prefix <prefix> --environment <env> [--dry-run]
```

It uninstalls every Model, which removes its Deployments and replicas through the location agents,
and waits until each is `removed`. Then it decommissions every satellite location and waits until
each is `decommissioned`. It exits 1 and lists anything still `removing`, `cleanup_pending` or
`cleanup_abandoned`. In that case, follow [Cleanup pending in a satellite location](#cleanup-pending-in-a-satellite-location)
before destroying anything. It decommissions locations through `modelctl-api` invoked directly,
so it needs `lambda:InvokeFunction` on that function, an administrator's permission. Run
`teardown-sweep-orphans.py` after the destroy as before.

## Home outage

When home is down, the locations keep running. Accepted jobs complete, and their results stay in the
location's job table and `modelctl-io` bucket for at least 7 days. Agents keep reconciling toward
the desired state they already have, and autoscaling, including scale-to-zero, behaves normally.
Agents never delete, drain or reconfigure anything only because home is unreachable. New
invocations, installs, upgrades and placement changes wait for home. On recovery, agents re-emit
their latest signed snapshots, and home converges within one 15-minute interval. No manual step is
needed unless a location stays `degraded` afterwards.
