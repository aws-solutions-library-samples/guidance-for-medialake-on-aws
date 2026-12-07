---
type: Domain Topic
title: Tenant membership and invitations
description: How users join, change role in, are suspended from and leave a tenant, how invitations work, and the rule that keeps an active administrator in every tenant.
status: draft
owners:
- media-platform
sources:
- id: tenants-manage-members
  title: backend/src/tenants/api/routes/manage_members.py
  resource: ../../../backend/src/tenants/api/routes/manage_members.py
- id: tenants-manage-invitations
  title: backend/src/tenants/api/routes/manage_invitations.py
  resource: ../../../backend/src/tenants/api/routes/manage_invitations.py
- id: tenants-repository
  title: backend/src/tenants/infra/repository.py
  resource: ../../../backend/src/tenants/infra/repository.py
- id: tenants-identity-directory
  title: backend/src/tenants/infra/identity_directory.py
  resource: ../../../backend/src/tenants/infra/identity_directory.py
- id: tenants-tenant-admins
  title: backend/src/tenants/infra/tenant_admins.py
  resource: ../../../backend/src/tenants/infra/tenant_admins.py
- id: shared-membership
  title: layers/shared-utilities/python/shared_utilities/membership.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/membership.py
- id: shared-membership-projection
  title: layers/shared-utilities/python/shared_utilities/membership_projection.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/membership_projection.py
- id: shared-tenant-admins
  title: layers/shared-utilities/python/shared_utilities/tenant_admins.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/tenant_admins.py
- id: shared-auth-utils
  title: layers/shared-utilities/python/shared_utilities/auth_utils.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/auth_utils.py
---

# Tenant membership and invitations

## Overview

A membership links one user to one tenant with a role and a status. The Tenants service adds,
lists, changes, suspends, reactivates and removes memberships, and stores invitations that a
person accepts to become a member. The service refuses a change that would remove the last active administrator of a tenant.

## Rules and behaviour

**Authorization.** Every member and invitation route passes a dual-path check in the handler. A
caller who holds the platform scope (`platform.members:read` or `platform.members:write`) may act
on any tenant. A caller who holds the tenant scope may act only when the tenant in the path equals
the tenant in the caller's token. The tenant scope is `members:read` for reading members,
`members:write` for changing members, and `members:invite` for every invitation route, including
the list. The edge maps member routes to `members:read` or `members:write` and invitation routes
to the same two permissions.

**Storage.** Memberships are rows in the Users table, written only through
`shared_utilities.membership.MembershipStore`. The role is `none`, `viewer`, `editor` or
`admin`; the status is `invited`, `active`, `suspended` or `removing`. A row without a status is
`active`. The routes in this service create `active` memberships and move them between `active`
and `suspended`.

**Adding a member.** `POST /tenants/{tenantId}/members` takes a `userId` and an optional `role`
that defaults to `viewer`.

1. The route answers 500 `INTERNAL_ERROR` when `USERS_TABLE_NAME` is not set.
2. It runs the dual-path check, then answers 404 when the tenant does not exist.
3. It reads the user's identity from Cognito (see below).
4. It creates the membership with a conditional write. An existing membership in any status
   answers 409 `ALREADY_A_MEMBER`.
5. It points the user's active tenant at this tenant only when the user has no active tenant.
6. It publishes `MemberAdded` and answers 201.

The route does not check the tenant's status or its `maxUsers` limit.

**Member list row.** The write in step 4 stores the user's list row (email, names, search text and
enabled state) together with the membership. The users list hides a membership row without an
email, and a list that repairs a row and then queries the eventually consistent members index can
miss the row it repaired. Writing the complete row at creation avoids that. The identity comes
from Cognito through `infra/identity_directory.py`: `AdminGetUser` first, then `ListUsers`
filtered by `sub` for a federated user whose username is not their `sub`. Only a value shaped
like a UUID reaches the filter. The read is best-effort and runs after the authorization check. An
unknown identity, a Cognito fault or a missing `COGNITO_USER_POOL_ID` still creates the membership
and answers 201, with no list row; the response is the same in every case. The Users service
completes such a row on a later list.

This service reads Cognito itself instead of calling another service, so the list row is complete
when the membership is written.

**Listing members.** `GET /tenants/{tenantId}/members` queries the members index of the Users
table with `pageSize` (1 to 100, default 50) and an optional `cursor`. A cursor is checked to
belong to the tenant in the path; one that does not decode, or that names another tenant, answers
400. Read errors propagate rather than returning an empty page.

**Changing a role.** `PATCH /tenants/{tenantId}/members/{userId}/role` takes a `role` of `none`,
`viewer`, `editor` or `admin`. It answers 404 when the user is not a member. When the role differs
from the current one, it applies the last-administrator rule, writes the role and publishes
`MemberRoleUpdated` with the previous and new role.

**Suspending and reactivating.**

- `POST /tenants/{tenantId}/members/{userId}/suspend` pauses a member's access to this tenant and deletes nothing.
  It answers 409 `SELF_TARGET` when the target is the caller, 404 when the user is not a member,
  and applies the last-administrator rule. It moves the membership from `active` to `suspended`
  conditionally and publishes `MemberSuspended`. A membership that is not `active` answers 409
  `MEMBERSHIP_NOT_ACTIVE`.
- `POST /tenants/{tenantId}/members/{userId}/reactivate` moves a `suspended` membership to `active` and publishes
  `MemberReactivated`. A missing membership answers 404 `NOT_A_MEMBER`; a membership that is not
  `suspended` answers 409 `MEMBERSHIP_NOT_ACTIVE`.
- Suspension applies to one tenant, so the person's other tenants are unaffected. The token
  pre-generation Lambda gives a suspended member no claims for the tenant on the next refresh.

**Removing a member.** `DELETE /tenants/{tenantId}/members/{userId}` answers 404 when the user is
not a member, applies the last-administrator rule, deletes the membership, deletes the user's
active-tenant pointer when it names this tenant, publishes `MemberRemoved` and answers 204.

**The last administrator is protected.** A role change to a different role, suspend and
remove call `shared_utilities.tenant_admins.TenantAdmins.guard`. It collects the active members
who hold `*:*` through their role, an active team or a direct grant, computes the holders again
as if the change were applied, and refuses with 409 `CANNOT_REMOVE_LAST_ADMIN` when the tenant currently has
an administrator and would have none afterwards. Only active memberships and active teams
count. The directory reads the Users, Permissions and Teams tables. When one of
`USERS_TABLE_NAME`, `PERMISSIONS_TABLE_NAME` or `TEAMS_TABLE_NAME` is not set, the check counts
active members with the role `admin` instead, and refuses a change to an administrator when that
count is 1 or less.

**Invitations.** An invitation is stored as two rows in the Config table: a tenant-scoped row at
`TENANT#{tenantId}` and `INVITE#{email}`, and a token pointer at `INVITE_TOKEN#{token}` and
`INVITE`. Both carry the role, status, timestamps and an epoch `ttl`. The email is trimmed and
lowercased. The token is 32 random bytes encoded as URL-safe text. The service returns no token
in any response and sends no message; the invitation response lists the tenant, email, role,
status, inviter and timestamps.

- `POST /tenants/{tenantId}/invitations` takes an `email` and a `role` (default `viewer`),
  answers 404 `TENANT_NOT_FOUND` for an unknown tenant, and answers 201. An existing invitation
  for the same email is replaced in either status. The expiry is 7 days after creation.
- `GET /tenants/{tenantId}/invitations` lists every invitation of the tenant in one page. A
  `pending` invitation past `expires_at` is reported as `expired`.
- `POST /tenants/{tenantId}/invitations/{email}/resend` answers 404 `INVITATION_NOT_FOUND` for an unknown email
  and 409 `ALREADY_ACCEPTED` for an accepted invitation. Otherwise it issues a new token, resets
  the status to `pending` and the expiry to 7 days, and keeps the role.
- `DELETE /tenants/{tenantId}/invitations/{email}` sets the status of both rows to `revoked` and answers 204.
  It answers 404 for an unknown email.
- `POST /invitations/accept` takes the `token`. It has no edge permission, because the caller is
  not yet a member of any tenant; the handler validates the invitation instead.

**Accepting an invitation.** The route runs these checks in order:

1. `USERS_TABLE_NAME` is set (500 `INTERNAL_ERROR`).
2. The token resolves to an invitation (404 `INVITATION_NOT_FOUND`).
3. The invitation is not expired (410 `INVITATION_EXPIRED`), not accepted (409
   `ALREADY_ACCEPTED`) and not revoked (410 `INVITATION_REVOKED`).
4. The caller's email equals the invited email, compared without regard to case (403
   `INVITATION_WRONG_ACCOUNT`). A caller with no email fails this check.

It then creates the membership with the invited role unless one exists, with the caller as the
member and the list row from Cognito, points the caller's active tenant here when the caller has
none, marks both invitation rows `accepted`, publishes `MemberAdded` and answers 200 with the
tenant identifier, the role and the status `accepted`. An accept for a user who already has an
`active` membership leaves that membership unchanged. A second accept of the same invitation
answers 409 `ALREADY_ACCEPTED`. When the caller already has a membership that is not `active`,
the pointer step answers 409 `MEMBERSHIP_NOT_ACTIVE` and the invitation stays `pending`.

The route does not read the tenant record, so an invitation for a tenant that is suspended,
inactive or deleted still creates a membership. Creating an invitation checks only that the tenant
exists. The status update of the two invitation rows logs a failure and continues, so accept and
revoke answer success even when a row is not updated.

**Expiry.** The invitation rows carry a numeric `ttl`, but the stack for the Config table
declares no time-to-live attribute, so rows are not removed. Status is derived from `expires_at`
whenever a row is read.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> active: add member, accept invitation
    active --> suspended: suspend
    suspended --> active: reactivate
    active --> [*]: remove
    suspended --> [*]: remove
```

The diagram shows the membership statuses the Tenants routes set and the routes that move between
them.

| Invitation status | Set by |
|---|---|
| `pending` | Create, resend |
| `accepted` | Accept |
| `revoked` | Revoke |
| `expired` | Derived on read from `expires_at`; never stored |

## Interfaces

The routes are in [API](api.md). The events `MemberAdded`, `MemberSuspended`,
`MemberReactivated`, `MemberRemoved` and `MemberRoleUpdated` are in [events](events.md). The
Users service reads the same membership rows to build its users list; see
[users](../users/overview.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `ALREADY_A_MEMBER` | 409 | Adding a user who has a membership. |
| `NOT_A_MEMBER` | 404 | Reactivating a user with no membership. |
| `MEMBERSHIP_NOT_ACTIVE` | 409 | Suspending a membership that is not `active`, reactivating one that is not `suspended`, or accepting an invitation when the caller's membership is not `active`. |
| `SELF_TARGET` | 409 | Suspending the caller's own membership. |
| `CANNOT_REMOVE_LAST_ADMIN` | 409 | The change leaves the tenant without an active administrator. |
| `TENANT_NOT_FOUND` | 404 | Creating an invitation for an unknown tenant. |
| `INVITATION_NOT_FOUND` | 404 | No invitation for the email or token. |
| `ALREADY_ACCEPTED` | 409 | Resending or accepting an accepted invitation. |
| `INVITATION_EXPIRED` | 410 | Accepting after `expires_at`. |
| `INVITATION_REVOKED` | 410 | Accepting a revoked invitation. |
| `INVITATION_WRONG_ACCOUNT` | 403 | The caller's email differs from the invited email. |
| `FORBIDDEN` | 403 | Neither the platform scope nor the tenant scope in the caller's own tenant. |
| `BAD_REQUEST` | 400 | A body that fails validation, or an invalid member cursor. |
| `INVALID_JSON` | 400 | A request body that is not valid JSON. |
| `NOT_FOUND` | 404 | Role change, suspend or remove for a user with no membership, or a member route for an unknown tenant. |
| Framework validation | 422 | `pageSize` outside 1 to 100. The body has `statusCode` and a `detail` list of locations and types, not the service error body. |
| `INTERNAL_ERROR` | 500 | `USERS_TABLE_NAME` is not set. |

## Limits

| Limit | Value |
|---|---|
| Page size for members | 1 to 100, default 50 |
| `userId` length | 1 to 128 characters |
| Invitation email length | 3 to 254 characters |
| Invitation lifetime | 7 days |
| Acceptance token length | 8 to 128 characters |

## Related

- [Overview](overview.md)
- [Lifecycle](lifecycle.md)
- [Events](events.md)
- [Users](../users/overview.md)
- [Teams](../teams/overview.md)
- [Authentication and authorization](../../concepts/authentication-authorization.md)
