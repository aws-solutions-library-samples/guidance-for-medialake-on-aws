---
type: Runbook
title: 'Runbook: tenant erasure did not finish'
description: How to tell that a deleted tenant's erasure never verified, where a failed erasure message lands, and how to re-run it with the platform-admin re-drive route.
status: draft
generated:
  by: agent/kiro
  at: '2026-12-11T04:00:00+00:00'
sources:
- id: redrive-route
  title: Tenants routes (delete and re-drive)
  resource: ../../backend/src/tenants/api/routes/manage_tenants.py
- id: route-permissions
  title: Route permissions
  resource: ../../backend/src/auth/custom_authorizer/route_permissions.py
- id: audit-deprovision
  title: Audit deprovision and verification worker
  resource: ../../backend/src/audit/workers/deprovision_tenant/handler.py
- id: verification
  title: Expected erasure domains
  resource: ../../backend/src/audit/domain/erasure_verification.py
- id: audit-stack
  title: Audit stack (erasure worker, failure destination, DLQ)
  resource: ../../infra/stacks/audit_service_stack.py
---

# Runbook: tenant erasure did not finish

`DELETE /tenants/{id}` removes the tenant row and publishes `TenantDeletionRequested` once. Each
of the 18 domains in `EXPECTED_ERASURE_DOMAINS` erases its own data and publishes
`TenantDataErased`; the audit service records each ack under `PK=ERASURE#{tenant}`,
`SK=ACK#{domain}` and publishes `TenantErasureVerified` when the last one arrives. Nothing
publishes the request a second time, so a domain that failed leaves the tenant unverified until
someone re-drives it.

## Where a failed erasure goes

Every erasure worker ends in an alarmed dead-letter queue (DLQ):

| Delivery shape | Domains | A failure that exhausts retries |
|---|---|---|
| Rule, then a managed queue, then the worker (partial-batch reporting) | assets, connectors, notifications, permissions, config, authz-projection, search-saved-matches, collections, me, agents | Lands in the queue's own DLQ after the receive count. |
| Rule, then the worker directly (asynchronous invoke) | audit, users, teams, templates, pipeline-state, entities | Lambda retries twice, then the invoke configuration sends the event to the worker's DLQ. The rule target's DLQ catches only a failed delivery, never a failed run. |

Before this change audit, teams, templates and pipeline-state had no failure destination, so a
run that raised (an OpenSearch 403, a throttled delete) was dropped with no trace. A worker also
fails its invocation now when the bus does not accept its ack, instead of finishing without one.

A DLQ message means the erasure of that domain did not complete. Read it, fix the cause, then
re-drive (below). The alarm on the DLQ's depth is the page.

## Find a tenant that is stuck

1. List the tenant's acks in the audit table: items with `PK = ERASURE#{tenant}`. A verified
   tenant has 18 `ACK#` items and an audit event `TenantErasureVerified`.
2. The domains missing from the acks are the ones that did not finish (compare with
   `EXPECTED_ERASURE_DOMAINS`).
3. Check those domains' DLQs and worker logs for the failure.

## Re-run the erasure

Call, as a user holding `platform.tenants:delete`:

```http
POST /tenants/{tenantId}/erasure/redrive
Authorization: Bearer <token>
```

It answers 202 and publishes `TenantDeletionRequested` again, with `requested_by` set to the
caller. The audit domain records the event like every other bus event. It refuses with 409 when
the tenant row still exists (`TENANT_NOT_DELETED`: delete it first) and for the `default` tenant.

Every domain's erasure is safe to repeat: it deletes what is left (page checkpoints resume, an
absent object or row is not an error) and acks again. Two things to know:

* Acks from the first run are kept. When the last missing domain acks, the tenant verifies. The
  audit worker also runs one more erase pass over the audit rows and search documents before it
  publishes `TenantErasureVerified`, so the audit domain's own re-run can publish a second
  `TenantErasureVerified` if it acks after the others. Treat the event as "at least once".
* The tenants domain acks only from the delete route, and its ack from the first run stays.

Watch the acks until all 18 are present and `TenantErasureVerified` is in the audit trail.

## Tenants erased on a build whose audit worker failed

A tenant erased on a build whose audit worker failed against OpenSearch can have no `audit` ack,
and may have leftover `asset_seq` rows. Once the fixed build is deployed, re-run each such tenant:

```http
POST /tenants/tnt_<id>/erasure/redrive
```

The assets worker deletes the leftover `asset_seq` rows in its closing pass, the audit worker
acks, and each tenant verifies when the last ack lands.
