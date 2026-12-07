---
type: Domain Topic
title: Users list read model
description: How the tenant user list reads identity attributes mirrored onto membership rows, and
  how the service keeps the mirror consistent with Cognito.
status: draft
owners:
- media-platform
sources:
- id: users-repositories
  title: backend/src/users/infra/repositories.py
  resource: ../../../backend/src/users/infra/repositories.py
- id: users-services
  title: backend/src/users/domain/services.py
  resource: ../../../backend/src/users/domain/services.py
- id: membership-projection
  title: layers/shared-utilities/python/shared_utilities/membership_projection.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/membership_projection.py
- id: membership-store
  title: layers/shared-utilities/python/shared_utilities/membership.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/membership.py
- id: users-admin-routes
  title: backend/src/users/api/routes/admin_users.py
  resource: ../../../backend/src/users/api/routes/admin_users.py
---

# Users list read model

## Overview

`GET /users` pages the members of one tenant from the `GSI1` index of the `users` table
(`GSI1PK = TENANT#{tenantId}`, `GSI1SK = MEMBER#{userId}`). A DynamoDB filter can see only
attributes of the row it reads, so each membership row carries a copy of the identity attributes
the list filters and returns. Cognito remains the source of truth. The tenant scope is a key
condition, so the page size and the cursor describe the tenant's own members.

## Rules and behaviour

### The mirror

The mirror consists of `email`, `given_name`, `family_name`, `enabled`, `user_status`,
`created_at`, `search_text`, `mirror_version` and `identity_synced_at`. `search_text` is the
lower-cased concatenation of the given name, family name and email, which supports a
case-insensitive substring search. The shape is defined once, in
`shared_utilities.membership_projection`, and every writer of a membership row uses it:

- user creation, enable, disable, rename and password reset in the Users service;
- adding a member and accepting an invitation in the Tenants service;
- the first sign-in of a federated user, in the post-authentication handler;
- the provisioning of a tenant's first administrator;
- the seed of the initial administrator.

A writer stores the complete row in the write that creates or changes the membership. The index
is eventually consistent, so a row that is repaired and then queried in the same request could
otherwise be missed.

### Listing

1. The service repairs stale rows (see below), then queries the index.
2. The query keeps only rows that have `email`. A row without it is either not yet mirrored or
   belongs to an identity that Cognito does not have, and stays out of the list.
3. `q` filters on `search_text`. `status=enabled` and `status=disabled` filter on `enabled`.
   `status=pending` filters on `user_status` being `FORCE_CHANGE_PASSWORD` or `RESET_REQUIRED`.
4. DynamoDB applies a filter after it reads a page, so the service reads further pages until the
   requested page is full, up to 10 query pages. When the cap ends the read early, the response
   is a short page with a cursor, so the client keeps paging.
5. When a read returns more rows than the page holds, the cursor is built from the last row
   returned, so the extra rows are not skipped.
6. The cursor is opaque. It must name the caller's tenant index key and carry only string values;
   anything else answers `INVALID_CURSOR`.

### Read-repair

Before each list, the service selects up to 100 membership rows of the tenant whose mirror needs
repair, reads each from Cognito, and rewrites the mirror. A row needs repair when it matches any
of three conditions:

| Condition | Cause |
|---|---|
| It has no `email`, or no `mirror_version`. | The membership was written by a path that stores no mirror, or by a writer whose identity read failed. |
| Its `mirror_version` differs from the current version, 2. | The shape of the mirror changed. Raising the version causes every row to be rewritten once from Cognito. |
| Its `user_status` is pending and its `identity_synced_at` is absent or older than 300 seconds. | A pending status changes in Cognito when the person signs in, without any write to the table. |

Repair is best effort per user. A Cognito fault leaves the row for the next list. An identity that
Cognito does not have leaves the row unmirrored and out of the list. A failed scan for stale rows is
logged and the list proceeds. The scan reads at most 10 query pages.

### Who owns `enabled`

The enable and disable path owns the `enabled` attribute. It writes the value it just set in
Cognito, after the Cognito call. Every other writer passes the identity it read before its own
Cognito call, and the repository writes `enabled` only when the row has none
(`if_not_exists`). Rename keeps both `enabled` and `user_status`, reset keeps `enabled`, and the
read-repair keeps `enabled` but overwrites `user_status`. As a result, raising the mirror
version does not rewrite `enabled`, and a stale identity read cannot set a disabled user back to
enabled. Two administrators who enable and disable the same user at
the same moment can leave the mirror on the value of the one whose write lands last.

A new user's row has no `identity_synced_at`, so the first list after the person's first sign-in
re-reads the row and records `CONFIRMED`.

## Interfaces

- `GET /users` in [API](api.md).
- Records: the membership row in [overview](overview.md#data-model).
- Shared code: `shared_utilities.membership.MembershipStore` writes the rows, and
  `shared_utilities.membership_projection` defines the mirror.

## Errors

| Code | Status | Condition |
|---|---|---|
| `INVALID_CURSOR` | 400 | The cursor is malformed, names another tenant, or has a non-string value. |

## Limits

| Limit | Value |
|---|---|
| Page size | Default 50, maximum 100. |
| Query pages read to fill one page | 10 |
| Rows repaired per list request | 100 |
| Re-check interval of a pending row | 300 seconds |
| Mirror version | 2 |

## Related

- [Overview](overview.md)
- [Administration](administration.md)
- [Tenants](../tenants/overview.md)
