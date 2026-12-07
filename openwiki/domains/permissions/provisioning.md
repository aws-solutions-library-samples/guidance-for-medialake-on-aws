---
type: Domain Topic
title: Provisioning and seeding
description: How the Permissions service seeds the system permission sets at deploy time, re-applies them to existing
  tenants, and provisions a new tenant and its first administrator.
status: draft
owners:
- media-platform
sources:
- id: provision-worker
  title: backend/src/permissions/workers/provision_tenant/handler.py
  resource: ../../../backend/src/permissions/workers/provision_tenant/handler.py
- id: seed-permission-sets
  title: infra/custom_resources/seed_permission_sets/handler.py
  resource: ../../../infra/custom_resources/seed_permission_sets/handler.py
- id: seed-initial-user-tenant
  title: infra/custom_resources/seed_initial_user_tenant/handler.py
  resource: ../../../infra/custom_resources/seed_initial_user_tenant/handler.py
- id: system-permission-sets
  title: layers/shared-utilities/python/shared_utilities/system_permission_sets.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/system_permission_sets.py
- id: system-seed-registry
  title: layers/shared-utilities/python/shared_utilities/system_seed_registry.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/system_seed_registry.py
- id: permissions-construct
  title: infra/constructs/domain/permissions_service.py
  resource: ../../../infra/constructs/domain/permissions_service.py
- id: permissions-constants
  title: infra/constants/_services/permissions.py
  resource: ../../../infra/constants/_services/permissions.py
- id: migration
  title: backend/src/permissions/migration/migrate_camelcase_items.py
  resource: ../../../backend/src/permissions/migration/migrate_camelcase_items.py
---

# Provisioning and seeding

## Overview

Every tenant needs the system permission sets, the role assignments and the resolved permissions
of its roles before anyone signs in. Two paths write them, both from the single definition in
`shared_utilities/system_permission_sets.py`. A custom resource seeds the `default` tenant when the
stack deploys and re-applies the system sets to every other tenant when the definitions change. The
provision worker seeds each new tenant and its first administrator when the Tenants service
publishes `TenantCreated`.

## Rules and behaviour

### Deploy-time seed

A CloudFormation custom resource calls the seed Lambda function (`permissions-seed`, prefixed by the resource prefix and the environment; Python 3.13, arm64,
five-minute timeout). Its properties are `TableName`, `DefaultTenantId` (`default`),
`EventBusName` and `DefinitionsHash`, the first 16 hexadecimal characters of the SHA-256 of
`system_permission_sets.py`. A change to that file changes the hash, which makes CloudFormation
send an update to the function on the next deploy.

| Request | Behaviour |
|---|---|
| Create | Writes the system sets, the role assignments and the role resolved permissions of the `default` tenant. An item that exists is kept. Records the hash in a marker item. |
| Update | Does the same and overwrites existing items, then reconciles the other tenants. |
| Delete | Retains the system sets. |

The system sets of the `default` tenant are `system-viewer`, `system-editor`,
`tenant-administrators` and `platform-operators`. The role assignments map `viewer`, `editor` and
`admin` to `system-viewer`, `system-editor` and `tenant-administrators`. The resolved permissions of each role are written with no expiry so that
the first token of a member has permissions before the resolve worker has run. The contents of the
sets are in [permission sets](permission-sets.md#system-sets).

### Reconciliation of existing tenants

On an update, the function finds every tenant that carries system sets by scanning the table for
`PERMISSION_SET` records whose identifier is a system-set identifier. For each tenant other than
`default` whose marker hash differs from the new hash, it:

1. overwrites the system sets that a non-default tenant has (every system set except `platform-operators`);
2. publishes `PermissionSetUpdated` for each of them, with `performed_by` set to `system`, so that
   the resolve worker recomputes every principal that holds them; and
3. records the new hash in the tenant's marker.

A tenant whose hash matches costs one read. The sweep does not touch sets that tenants authored,
and it does not rewrite assignments. The overwrite and the hash marker are written on every update. The
`PermissionSetUpdated` fan-out is published only when an event bus name is configured; without one,
the sets are overwritten and the hash is recorded without any recomputation of resolved
permissions. The sweep fails the update when the bus rejects an entry, so a lost fan-out is not
recorded as applied.

### Initial platform operator

A separate custom resource in the Users service deployment seeds the initial user: it makes the user
an active administrator of the `default` tenant. When the permissions table is configured, it also
writes a direct `USER` assignment of `platform-operators` and, if the user has no resolved record,
a resolved record with `platform.*:*`. The administrator role alone does not give platform
authority, because `*:*` does not reach the `platform` namespace.

### Provision worker

An EventBridge rule routes events with source
`media-lake.tenants` and detail type `TenantCreated` to the Lambda function
`permissions-provision-tenant-worker`. The event is described by `openwiki/contracts/tenant-created.md`.
The target retries twice and then sends the event to the dead-letter queue
`permissions-provision-tenant-worker-dlq`.

The worker acts as follows:

1. An event without `tenant_id` is skipped with the metric `TenantProvisioningSkipped`. An event for
   the `default` tenant is also skipped.
2. It writes the non-default system sets (`system-viewer`, `system-editor` and `tenant-administrators`), the role assignments and the role resolved
   permissions. Each write is conditional on the item being absent, so a repeated event changes
   nothing. A new tenant has no `platform-operators` set.
3. It seeds the tenant's other registered resources through the seed registry. The
   providers write the tenant's configuration row and its system collection types create-only. The
   default delegation postures are written as an upsert, so a repeated event rewrites the same
   posture. Postures are written to the Config table at partition key
   `TENANT#{tenantId}` and sort key `DELEGATION#{capability}`. When `CONFIG_TABLE_NAME` is not set,
   the worker raises, so the invocation retries and then goes to the dead-letter queue.
4. When the event carries `first_admin_email`, it creates the first administrator. It calls Cognito
   `admin_create_user` with the email, `email_verified` set to `true`, `custom:tenant_id` set to the
   new tenant, the optional given and family names, and the invitation delivered by email. When the
   user already exists, it reads the existing user's subject.
5. It makes that user an active `admin` member of the tenant through the shared membership store,
   with `invited_by` set to `system`, and sets the user's active tenant when the user has none. An
   existing membership and an existing active tenant stay as they are, so an administrator of
   another tenant is not moved. The role's resolved permissions give the first token `*:*`.
6. When the event carries no first administrator, the worker logs a warning and records
   `TenantProvisionedWithoutAdmin`; the tenant keeps its seeded sets.

An error in any step raises after the worker records `TenantProvisioningFailed`, so the target
retries and the event reaches the dead-letter queue if the failure persists. A failure is therefore visible as a metric and, after the retries, as a dead-letter message. A
run that completes records `TenantProvisioned`.

The worker writes the Users table and calls Cognito itself and does not import the code of the
Tenants or Users services. The permissions domain layer and those services each package their own
`domain` package, so a shared import would collide at run time. Cross-service coordination uses
events only.

### Data migration tool

`backend/src/permissions/migration/migrate_camelcase_items.py` is a command-line tool, not a
deployed function. It rewrites permission-set, assignment and resolved-permissions items whose
business attributes use camelCase to snake_case, and maps a legacy `id` to `permission_set_id`. It
keeps the structural keys and the `permissions` value, writes each item in place, and supports a
`--dry-run` option. Running it twice gives the same result.

## Interfaces

| Interface | Reference |
|---|---|
| Event consumed | `TenantCreated`, described by `openwiki/contracts/tenant-created.md`. |
| Events published | `PermissionSetUpdated`, by the reconciliation. See [events](events.md). |
| Tables written | Permissions, Users, Config. |
| Cognito actions | `AdminCreateUser`, `AdminGetUser`. |

## Errors

| Condition | Result |
|---|---|
| No `tenant_id` in the event | Skipped; metric `TenantProvisioningSkipped`. |
| `CONFIG_TABLE_NAME` not configured | The worker raises; retry, then dead-letter queue. |
| Cognito reports that the user exists | The existing user is used. |
| The subject of the first administrator cannot be resolved | The membership is not written and the worker logs a warning; the tenant keeps its seeded sets. |
| The bus rejects a reconciliation entry | The seed function fails the update. |

## Limits

| Limit | Value |
|---|---|
| Retries of the provision worker target | 2 |
| Timeout of the seed function | 5 minutes |
| Length of the definitions hash | 16 hexadecimal characters |

## Related

- [Permission sets](permission-sets.md)
- [Resolution](resolution.md)
- [Events](events.md)
- [Overview](overview.md)
- [Tenants](../tenants/overview.md)
- [Users](../users/overview.md)
