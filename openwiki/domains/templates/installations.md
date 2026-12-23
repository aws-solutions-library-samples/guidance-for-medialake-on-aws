---
type: Domain Topic
title: Templates installations
description: How installations and shared installed resources record what a tenant runs, how an install resolves against them, how upgrade and uninstall reconcile with tenant edits, and how lineage and tenant erasure work.
status: draft
owners:
- media-platform
sources:
- id: installations-routes
  title: backend/src/templates/api/routes/installations.py
  resource: ../../../backend/src/templates/api/routes/installations.py
- id: installations-domain
  title: backend/src/templates/domain/installations.py
  resource: ../../../backend/src/templates/domain/installations.py
- id: sharing
  title: backend/src/templates/domain/sharing.py
  resource: ../../../backend/src/templates/domain/sharing.py
- id: resolution
  title: backend/src/templates/domain/resolution.py
  resource: ../../../backend/src/templates/domain/resolution.py
- id: reconcile
  title: backend/src/templates/domain/reconcile.py
  resource: ../../../backend/src/templates/domain/reconcile.py
- id: update-plan
  title: backend/src/templates/domain/update_plan.py
  resource: ../../../backend/src/templates/domain/update_plan.py
- id: lineage-domain
  title: backend/src/templates/domain/lineage.py
  resource: ../../../backend/src/templates/domain/lineage.py
- id: rollback-domain
  title: backend/src/templates/domain/rollback.py
  resource: ../../../backend/src/templates/domain/rollback.py
- id: installations-repository
  title: backend/src/templates/infra/installations_repository.py
  resource: ../../../backend/src/templates/infra/installations_repository.py
- id: installation-effects
  title: backend/src/templates/infra/installation_effects.py
  resource: ../../../backend/src/templates/infra/installation_effects.py
- id: installation-planner
  title: backend/src/templates/infra/installation_planner.py
  resource: ../../../backend/src/templates/infra/installation_planner.py
- id: update-planner
  title: backend/src/templates/infra/update_planner.py
  resource: ../../../backend/src/templates/infra/update_planner.py
- id: update-task
  title: backend/src/templates/workers/import_task/update.py
  resource: ../../../backend/src/templates/workers/import_task/update.py
- id: lineage-worker
  title: backend/src/templates/workers/lineage_events/handler.py
  resource: ../../../backend/src/templates/workers/lineage_events/handler.py
- id: deprovision-worker
  title: backend/src/templates/workers/deprovision_tenant/handler.py
  resource: ../../../backend/src/templates/workers/deprovision_tenant/handler.py
- id: destinations
  title: backend/src/templates/infra/destinations.py
  resource: ../../../backend/src/templates/infra/destinations.py
---

# Templates installations

## Overview

An installation is one tenant's standing install of one catalog entry. An installed resource is the
tenant's one copy of a catalog resource, shared by every installation that uses it. Install, upgrade
and uninstall are jobs on the import machine; see [imports](imports.md). This page describes the
records those jobs maintain and the decisions they make about them.

## Rules and behaviour

### Records

Both records live in the `template-imports` table under `PK = TENANT#{tenantId}`.

| Item | Sort key | Content |
|---|---|---|
| Import job | `IMPORTJOB#{sortableId}` | The job. The sort key embeds a millisecond timestamp, so the tenant's list is newest first without an index. |
| Concurrency counter | `IMPORTCONTROL` | The number of unsettled jobs. |
| Installation | `INSTALL#{plane}:{entryId}` | Version, `state`, `resources` (logical id to resource key), `runtime_ids`, `destinations`, `variables`, `bindings`, `models` (what the last install or upgrade's model requests ended with), `last_job_id`, `installed_by`, `system_installed`, `first_installed_at`, `installed_at`, `upgraded_from`, `upgraded_by_job` and `revision`. |
| Installed resource | `IRES#{kind}:{resourceRef}` or `IRES#{kind}:{resourceRef}#{installation}` for a private instance | Runtime id, version, `state`, scope, consumers with their declared range and pinned version, the render context, `created_by_job`, lease, `removed_reason` and `revision`. |
| Lineage | `LINEAGE#{destination}#{runtimeResourceId}` | The entry and version a runtime resource came from, and whether it is live. |

The table has no global secondary index and no stream. The key of an installation is
`{plane}:{entryId}`, because entry ids are unique only within a plane.

An installation has a `state` of `installing`, `installed`, `upgrading`, `uninstalling` or
`partial`. `partial` means the last install finished without landing every resource. An installed
resource has a `state` of `pending` (a create is in flight under a lease), `live`, `upgrading`,
`retained`, or `removed`, and a `scope` of `tenant` or `platform`.

A write that changes who owns or uses a shared record is conditional:

- **lease.** A job that creates or upgrades a resource takes its lease when the plan is frozen.
  Creating the record and taking the lease are one conditional write, so two imports of packages that
  share a schema cannot both create it. A lease lasts 31 days, one day more than the longest park,
  so a job that dies does not strand a resource and a job that waits does not lose its lease.
- **land.** Only the lease holder makes a resource live. `land` stores the job's render inputs on the
  record, converting floats to decimals, because a fractional variable would otherwise fail the write
  and the finalize step would delete the still-`pending` record.
- **adopt.** Adding a consumer succeeds only while the resource is live at the version the plan
  resolved against.
- **release.** Removing a consumer returns the remaining consumers, so the caller knows whether the
  resource has no consumer left.

### Sharing

A catalog resource exists at most once per tenant and partition, whichever package or standalone
import references it. A second package that asks for it becomes another consumer.

| Class | Kinds | Rule |
|---|---|---|
| Identity-bearing | `schema`, `entity-view`, `node`, `skill` | The destination's identity is authored in the body, so the copy is always shared. |
| Instance-capable | `pipeline`, `prompt`, `agent` | Shared by default. A package may declare `instance: private` on its reference to get its own copy, keyed to the installation. |

A `prompt` and a `schema` keep their identity while archived, so creating them again collides with
the archived copy. The other kinds free the identity on removal.

### Resolution

One planner decides, for each resource of an entry, to `create`, `adopt`, `upgrade` or `release` it, or
to block the whole install. The rules apply in this order:

1. A resource exists once. A second request is a consumer, never a copy.
2. If the installed version already satisfies the installing entry's declared range, it is adopted. An
   install does not move a resource because a newer version exists.
3. If the installed version is below the new range, the resource is upgraded to a version that
   satisfies the new range and every other consumer's range. The author's pinned version is preferred
   when it qualifies.
4. An installed version above the new range blocks. A resource is never downgraded.
5. One blocked resource makes the install non-executable, so nothing is created (`TEMPLATE-033`).

A consumer is labelled `pinned` when the final version is the exact one its release was published
against, and `declared` when it is inside its range but was never published with it.

A blocker has one of these codes: `incompatible_consumer`, `installed_too_new`, `platform_managed`,
`unmanaged_conflict`, `resource_busy`, `no_published_version`, `private_not_allowed` or
`archived_in_destination`. A blocker carries a message and, where one exists, the release that would
clear it.

### Reinstalling a retired prompt or schema

A prompt or schema that an uninstall removed leaves a `removed` marker on the installed resource, and
the marker records `removed_reason`. The reason is `uninstalled` from an uninstall, `rolled_back` from a
rollback, `superseded`, or `destination_removed` from a lifecycle event. The lifecycle event sets a
reason only where none is recorded, because a destination echoes the service's own removals: archiving a
prompt on uninstall publishes `PromptArchived`, and applying it would relabel the uninstall as the
tenant's archive.

A reinstall revives the marker only when the reason is one of `uninstalled`, `rolled_back` or
`superseded`. A prompt or schema the tenant archived (`destination_removed`) blocks with
`archived_in_destination` and a message that does not offer a restore. Reviving a schema mints and
publishes the next major version through the schema update path, because a schema has no restore route.
Reviving a prompt first calls the destination's restore route, `POST /prompts/{id}/restore`, and then
publishes the release as its next version. A restore the Prompts service refuses fails the row and
leaves the marker. The upgrade lease records `lease_revive`, so a revive that does not land puts the
marker back. After a revive, the modification baseline moves past the revive's own write, or the next
uninstall would read the publish as a tenant edit.

An uninstall deprecates every active major of a schema block, not only the first, by listing the
block's versions (up to 200) and deprecating each active one. A block with no active major counts as removed. A block
that holds only a draft is refused.

### Upgrade

An upgrade moves an installation to a newer release. It is addressed by installation, so it does not
depend on which job created a shared resource or whether that job still exists.

| Route | Behaviour |
|---|---|
| `POST /templates/installations/{plane}/{entryId}/upgrade/preview` | Reconciles the installation against `toVersion` (the newest visible version when omitted) and persists nothing. Returns the update plan and the installation plan. |
| `POST /templates/installations/{plane}/{entryId}/upgrade` | Recomputes and freezes the plan, then starts an `update` job. `toVersion` is required, so the job cannot move to a release published after the preview. |

Both need `templates:import`. An installation made by the deploy installer additionally needs
`templates:admin`. A second operation on an installation that a running job is changing is refused
(`TEMPLATE-023`). A submit is also refused when the target adds variables the request does not supply,
when the plan has blockers (`TEMPLATE-033`), when a choice names a resource that is not conflicted or
cannot take that choice, or when the upgrade would change nothing. `variables` accepts only values for
variables the target release declares and the original install did not supply; a value for a variable the
install already has is refused by name.

The plan is per resource. Each resource has a disposition:

| Disposition | Meaning |
|---|---|
| `add` | In the target, not in the installed release. Created. |
| `adopt` | In the target and already installed by another entry within range. This installation becomes a consumer. |
| `update` | In both, and the author changed something the tenant did not. |
| `unchanged` | Nothing to do. |
| `removed_from_template` | In the installed release only. The installation stops consuming it. |
| `conflict` | The author and the tenant changed the same field differently. The job parks. |
| `refused` | The resource cannot be reasoned about: the base failed its checksum, the item route did not answer, the destination has no update route, or the tenant deleted the resource. |

The reconcile is three-way. The base is the installed release rendered again with the render context
stored on the resource, and is checked against the release's checksum. The tenant's copy is read from the
destination. The target is the new release rendered with the same variables. Only the leaf paths present in
the base or the target are compared. Keys are normalised to one case. List items with an identity are matched
by that identity. A governed path that the destination did not return is unobservable and not unchanged; a
resource whose changed paths are unobservable cannot be merged.

A tenant's choice for a conflicted resource is `keep_mine`, `take_theirs` or `merge`. `keep_mine` is always
available. `take_theirs` needs the destination to be reversible. `merge` applies the non-conflicting changes
and keeps the tenant's value on conflicting fields, and only where drift is observable. How the update lands
depends on the kind:

| Kind | Update | Effect |
|---|---|---|
| `schema` | Mint a new version, then publish | Additive. The old version stays. |
| `prompt` | `PUT` the draft, then publish a new version | Additive. |
| `pipeline` | `PATCH`, then redeploy | Mutates. |
| `agent` | `PATCH` in place | Mutates with no prior version. It is the only irreversible update, and the plan lists it in `irreversible`. |

A conflict parks the job in `awaiting_conflict_resolution`. `POST /templates/imports/{jobId}/conflicts`
answers it with a `choices` map and resumes the same execution. A precondition that fails during the run is
recorded `conflict` and the job finalizes: the plan is stale, and the answer is to preview again. A destination
that publishes no precondition header is read just before the write, which is not atomic.

A schema update also sends the block's `description` and `presentation` with `PATCH /schemas/blocks/{id}`. The
client reads the block first and sends its `ETag` as `If-Match`, because that route requires one. A read that
fails is classified as an update failure, and a read with no `ETag` is refused, so the `PATCH` is never sent
unconditioned.

An in-place upgrade moves the modification baseline of each upgraded resource with a conditional write, only
when no tenant edit survives: the choice was not `keep_mine` or `merge`, the plan saw no conflict, unobservable
path or unconverged tenant drift, and the destination's preview-time counter or timestamp had not moved past the
baseline. Anything uncertain keeps the old baseline, so a later uninstall retains a resource and does not delete
one. Top-level `template_id` and `template_version` fields are lineage, not governed content, so they do not
count as drift. The pipeline destination sends `templateVersion` on an upgrade.

A job that only adopts, on an installation that already exists at that version, keeps the installation's
variables, bindings, `installed_by`, `last_job_id` and `installed_at`, because it rendered nothing. The decision
reads the plan rows' `action`, not their `create_status`. A re-import that repairs a partial installation, with at
least one `create` row, still records its own values for the whole installation.

### Uninstall

`DELETE /templates/installations/{plane}/{entryId}` starts an `uninstall` job and needs `templates:import`. It
releases every resource the installation consumes. A resource another installation still uses keeps running. A
resource this installation was the last consumer of is removed, unless the tenant modified it since it was
installed, in which case it is kept and becomes the tenant's own. The decision uses the same modification
verdict as rollback: a destination's edit counter when it publishes one, a timestamp otherwise, and retention
whenever the signal is unknown.

### Lineage

A lineage row records, for each runtime resource a job landed, the destination, runtime id, entry plane, entry id,
entry version, job id and whether the resource is live. Lineage is not subject to the job's 90-day retention, so a
resource still resolves back to its source after its job expires. Forward traceability, from a job to the resources
it created, ends with the job.

| Route | Answers |
|---|---|
| `GET /templates/imports/{jobId}/mappings` | Each runtime resource the job created and what it was made from. |
| `GET /templates/lineage/{destination}/{runtimeResourceId}` | The entry and version a runtime resource came from. |
| `GET /templates/installations` | Every installation of the tenant. |
| `GET /templates/installations/{plane}/{entryId}` | One installation with the shared records of every resource it consumes. |
| `GET /templates/installed-resources/{kind}/{resourceRef}` | One shared resource, its version, state and every installation that uses it. |

All need `templates:read`.

The lineage events worker is the only writer of resource liveness. It consumes destination lifecycle events and
updates the lineage row and the installed resource together. It deduplicates on `event_id` with a conditional write,
ignores an event for a resource it did not create, never writes a job item, and raises on an event that lacks its
tenant, subject or event id. The events and the destinations they map to are in [events](events.md).

### Tenant erasure

On `TenantDeletionRequested`, the deprovision worker deletes every item under `TENANT#{tenantId}` in the
`template-imports` table: installations, installed resources, leases, jobs, lineage and the concurrency counter. It
then publishes `TenantDataErased` with the domain `templates`, the number of items deleted and the erasure contract
version of the request, which defaults to `1`. The worker never erases the `default` tenant. It does not touch the
catalog table or the resources in the destination services; those belong to their owners.

## Errors

| Code | Status | Cause |
|---|---|---|
| `TEMPLATE-001` | 404 | The entry is not installed in this tenant, or the lineage record does not exist. |
| `TEMPLATE-003` | 403 | An installation made by the deploy installer needs `templates:admin`. |
| `TEMPLATE-023` | 409 | The upgrade has no effect, is blocked by a running job, or lacks variables or choices. |
| `TEMPLATE-033` | 409 | The plan has blockers. |
| `TEMPLATE-034` | 409 | Another job holds the lease of a shared resource. |

## Limits

| Limit | Value |
|---|---|
| Lease of a shared resource | 31 days |
| Variables in one upgrade request | 100 |
| Choices in one upgrade request | 100 |

## Related

- [Imports](imports.md)
- [Hydration](hydration.md)
- [Catalog](catalog.md)
- [Overview](overview.md)
