---
type: Domain Topic
title: External state machine targets
description: How the Integrations service registers external Step Functions state machines, discovers the
  state machines of the account, and maintains the IAM role that pipelines assume to start them.
status: draft
owners:
- media-platform
sources:
- id: integrations-sfn-routes
  title: backend/src/integrations/api/routes/sfn_targets.py
  resource: ../../../backend/src/integrations/api/routes/sfn_targets.py
- id: integrations-sfn-slug
  title: backend/src/integrations/domain/sfn_slug.py
  resource: ../../../backend/src/integrations/domain/sfn_slug.py
- id: integrations-sfn-repository
  title: backend/src/integrations/infra/sfn_target_repository.py
  resource: ../../../backend/src/integrations/infra/sfn_target_repository.py
- id: integrations-sfn-invoker-role
  title: backend/src/integrations/infra/sfn_invoker_role.py
  resource: ../../../backend/src/integrations/infra/sfn_invoker_role.py
- id: integrations-construct
  title: infra/constructs/domain/integration_service.py
  resource: ../../../infra/constructs/domain/integration_service.py
- id: integrations-constants
  title: infra/constants/_services/integration.py
  resource: ../../../infra/constants/_services/integration.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: nodes-sfn-client
  title: backend/src/nodes/api/sfn_targets_client.py
  resource: ../../../backend/src/nodes/api/sfn_targets_client.py
- id: external-sfn-step
  title: extensions/nodes/external-sfn-step/1.0.0/src/handler.py
  resource: ../../../extensions/nodes/external-sfn-step/1.0.0/src/handler.py
---

# External state machine targets

## Overview

A pipeline can start a Step Functions state machine that Media Lake does not manage. The external
Step Functions node never takes an ARN in its configuration. It names a registered target by
registration id, and the node resolves that id through this service at run time. The service keeps
the registry of targets, lists the state machines of its own account so that nobody types an ARN,
and keeps one IAM role per deployment that is allowed to start exactly the registered machines.

A target is registered in one of two ways.

| Mode | How it is created | Stored as |
|---|---|---|
| Explicit | An administrator calls `POST /integrations/sfn-targets`. Any account is allowed. | `registration_mode` `explicit` |
| Implicit | A pipeline save calls `POST /integrations/sfn-targets/ensure` for a state machine in the same account. | `registration_mode` `implicit` |

An administrator can revoke either kind afterwards with `DELETE /integrations/sfn-targets/{targetId}`.

## Rules and behaviour

### Registration ids

A registration id is a slug: lowercase letters and digits joined by single hyphens, 1 to 64
characters. It forms the last segment of the partition key and travels in URL paths, so no other
character is accepted. A caller may choose the id on explicit registration, or the service generates
a UUID. The id derived for an implicit registration is the slug of the state machine name:
lowercased, with each run of characters other than letters and digits replaced by one hyphen, and
no leading or trailing hyphen.

A state machine name is unique within an account and region, so a name maps to one slug that stays
the same across deployments, unlike an ARN or a generated id. Two names that differ only in
separators, such as `My_Machine` and `My-Machine`, produce the same slug. The service reports that
collision and does not choose between the machines.

### Register a target

`POST /integrations/sfn-targets` requires an administrator in the handler, in addition to the edge
permission `integrations:create`. The body carries `name` (1 to 128 characters), `accountId`,
`stateMachineArn`, and optionally `roleArn`, `description` (at most 512 characters) and `targetId`.

The service refuses the request with `400 SFN_TARGET_VALIDATION_FAILED` when:

- `targetId` is not a slug;
- `accountId` is not 12 digits;
- `stateMachineArn` is not a Step Functions state machine ARN, or is in a different account from
  `accountId`;
- `roleArn` is present and is not an IAM role ARN in `accountId`.

When `roleArn` is absent, the service uses the platform invoker role. A supplied `roleArn` is used as given, so an operator can keep a role of their own. The
service writes the row with status `active`, which fails with `409 SFN_TARGET_CONFLICT` when
the id exists. It rebuilds the invoker policy, which creates the platform invoker role if it does not exist whether or not the request supplied `roleArn`, tries to publish an audit event and returns `201` with the
row.

### Ensure a target

`POST /integrations/sfn-targets/ensure` takes `targetId` and an optional `stateMachineName`. It is
open to an administrator and to an internal service principal, and the edge permission is
`integrations.sfntargets:ensure`, which grants this one route. The Pipelines deploy worker calls it
for each `target_registration_id` of an external Step Functions node when a pipeline deploys. A
failed call does not fail the deploy, and the node refuses to run when the target stays
unregistered.

The service:

1. Validates the id as a slug (`400 SFN_TARGET_VALIDATION_FAILED`).
2. Returns the existing row with `created: false` when the id is registered. It writes nothing. This
   includes a deactivated row, so a pipeline save cannot undo an administrator's revocation, and an
   explicit registration keeps its ARN and role.
3. Lists the state machines of the account, without those whose name starts with `{stackPrefix}-`
   (`502 SFN_LIST_FAILED` when the listing fails).
4. Resolves the id to the one state machine whose name has that slug. Two such names return `409
   SFN_TARGET_AMBIGUOUS`. None returns `404 SFN_TARGET_NOT_FOUND`.
5. Compares `stateMachineName` with the resolved name when it is present, and returns `409
   SFN_TARGET_NAME_MISMATCH` when they differ.
6. Creates or finds the invoker role (`502 SFN_INVOKER_ROLE_FAILED` on failure) and writes the row
   with `registration_mode` `implicit` and the account of the service. A concurrent creation of the
   same id returns the existing row with `created: false`.
7. Rebuilds the invoker policy, tries to publish an audit event and returns `201` with `created: true`.

Only state machines of the same account can be ensured. A cross-account target needs an explicit
registration with an administrator and a role.

### Discover candidates

`GET /integrations/sfn-targets/candidates` lists the state machines of the account for the node
picker. It is open to an administrator and to an internal service principal; the Nodes service
calls it on behalf of the pipeline author, so the author needs no integrations permission. Each
candidate has `stateMachineArn`, `name`, `type`, `targetId`, `registeredAs` and `ambiguousName`.

- Machines whose name starts with `{stackPrefix}-` are left out, because every machine that Media
  Lake deploys carries that prefix, and offering one would let a pipeline start a platform machine.
  When `STACK_PREFIX` is not set, nothing is filtered.
- `targetId` is the slug of the name. It is empty when the name has no slug characters or when
  another candidate has the same slug. A candidate whose slug exceeds 64 characters is offered with that id, and `ensure` refuses it.
- `registeredAs` is the id under which the machine's ARN is already registered, or empty.
- The list is sorted by name without regard to case. A failed listing returns `502 SFN_LIST_FAILED`.

### Read and list

`GET /integrations/sfn-targets` lists the tenant's registrations, and `GET` `/integrations/sfn-targets/{targetId}` reads one, with `404 SFN_TARGET_NOT_FOUND` for an unknown id.
A full record has `targetId`, `name`, `tenantId`, `accountId`, `stateMachineArn`, `roleArn`, `description`,
`status`, `registrationMode`, `createdBy`, `createdAt` and `updatedAt`.

| Caller | List | Read one |
|---|---|---|
| Administrator | Full records | Full record |
| Internal service principal | `targetId`, `name`, `status`, `description` | Full record |
| Other user | `targetId`, `name`, `status`, `description` | `targetId`, `name`, `status`, `description` |

The external Step Functions node reads the full record, because it needs the ARNs to start the
machine. It treats a missing, unreadable or inactive target as a permanent error and never falls
back to an ARN found in its configuration. The Nodes service filters inactive targets out of the
picker.

### Deactivate a target

`DELETE /integrations/sfn-targets/{targetId}` requires an administrator in the handler. It sets the
status to `inactive`, rebuilds the invoker policy without the target, tries to publish an audit event and
returns the id with status `inactive`. The row stays in the registry. No route reactivates a target.
A deactivated target also stops an `ensure` of the same id from registering again.

### The invoker role

The role is named `{stackPrefix}-ext-sfn-invoker`. There is one per deployment, shared by every
tenant. The service creates it on first use with:

- a trust policy that names the account root as principal and allows `sts:AssumeRole` only to
  principals whose ARN matches `{stackPrefix}-pipe-role-*`;
- the permissions boundary from `EXT_SFN_INVOKER_BOUNDARY_ARN`, which caps the role at
  `states:StartExecution`, `states:DescribeExecution` and `states:StopExecution`;
- the tags `media_lake_managed` and `media_lake_stack_prefix`.

A role that already exists is left unchanged, including its trust policy and boundary.

After each registration, ensure and deactivation, the service rewrites the whole inline policy
`ExternalSfnInvokerPolicy` from the registry. It reads every active registration of every tenant,
because the role is shared. The policy allows `states:StartExecution` on each state machine ARN, and
`states:DescribeExecution` and `states:StopExecution` on the executions of each of them. With no
active target the service deletes the policy. A failure of the sync is logged and does not fail
the request; saving again repeats it. The registry read scans the table and filters, which is
acceptable because it runs only when a registration changes.

Each role the service creates is recorded in the runtime registry, with its boundary, so that
tenant teardown clears the boundary and deletes the role before the stack deletes the boundary
policy.

### Audit events

Each registration, ensure and deactivation tries to publish `SfnTargetRegistryMutated` with the action
(`register`, `ensure` or `deactivate`), tenant, user, target id, name and account id. A failed publish is logged and does not fail the request. See [events](events.md#delivery) for
the audit publish that fails.

## Interfaces

| Route | Caller |
|---|---|
| `GET /integrations/sfn-targets/candidates` | Administrator, internal service |
| `GET /integrations/sfn-targets`, `GET /integrations/sfn-targets/{targetId}` | Any holder of the edge permission |
| `POST /integrations/sfn-targets` | Administrator |
| `POST /integrations/sfn-targets/ensure` | Administrator, internal service |
| `DELETE /integrations/sfn-targets/{targetId}` | Administrator |

Events: `SfnTargetRegistryMutated`. See [events](events.md) and [API](api.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `ADMIN_REQUIRED` | 403 | The caller is not an administrator, and for candidates and ensure not an internal service either. |
| `SFN_TARGET_VALIDATION_FAILED` | 400 | An id, account or ARN fails the checks above. |
| `SFN_TARGET_CONFLICT` | 409 | An explicit registration uses an id that exists. |
| `SFN_TARGET_AMBIGUOUS` | 409 | Several state machine names have the slug of the id. |
| `SFN_TARGET_NAME_MISMATCH` | 409 | The id resolves to a different machine than the name sent. |
| `SFN_TARGET_NOT_FOUND` | 404 | The id is not registered, or on ensure no state machine in the account has that slug. |
| `SFN_LIST_FAILED` | 502 | The state machine listing failed. |
| `SFN_INVOKER_ROLE_FAILED` | 502 | The service could not create the invoker role. |

## Limits

| Limit | Value |
|---|---|
| Registration id | 1 to 64 characters |
| Target name | 1 to 128 characters |
| Target description | 512 characters |
| Account id | 12 digits |
| Invoker roles | One per deployment |

## Related

- [Overview](overview.md)
- [Events](events.md)
- [Pipelines](../pipelines/overview.md)
- [Nodes](../nodes/overview.md)
