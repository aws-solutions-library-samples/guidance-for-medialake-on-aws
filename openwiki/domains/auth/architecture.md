---
type: Domain Reference
title: Auth architecture
description: The components of the Auth service, what triggers each function, the stores it uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:AuthStack
- stack:AuthApiServiceStack
sources:
- id: auth-stack
  title: infra/stacks/auth_stack.py
  resource: ../../../infra/stacks/auth_stack.py
- id: auth-api-service-stack
  title: infra/stacks/auth_api_service_stack.py
  resource: ../../../infra/stacks/auth_api_service_stack.py
- id: authorization-stack
  title: infra/stacks/authorization_stack.py
  resource: ../../../infra/stacks/authorization_stack.py
- id: api-stack
  title: infra/stacks/api_stack.py
  resource: ../../../infra/stacks/api_stack.py
- id: collection-access-handler
  title: backend/src/auth/workers/collection_access/handler.py
  resource: ../../../backend/src/auth/workers/collection_access/handler.py
- id: auth-api-handler
  title: backend/src/auth/api/handler.py
  resource: ../../../backend/src/auth/api/handler.py
- id: auth-authorizer-handler
  title: backend/src/auth/custom_authorizer/handler.py
  resource: ../../../backend/src/auth/custom_authorizer/handler.py
- id: auth-pre-token
  title: backend/src/auth/pre_token_gen/handler.py
  resource: ../../../backend/src/auth/pre_token_gen/handler.py
provenance:
  extracted:
  - 'placeholder'
  inferred:
  - The components, triggers and stores of the Auth service.
---

# Auth architecture

## Components

```mermaid
flowchart LR
    client["Callers"] --> gw[API Gateway]
    gw -- REQUEST authorizer --> az["custom-authorizer, live alias"]
    az --> authtbl[(auth)]
    az --> keys[(api-keys)]
    az --> rate[(rate-limits)]
    az --> avp[Verified Permissions policy store]
    az --> bus{{Event bus}}
    az --> src[(Users, permissions, config, agents, assets, pipelines, upload aliases)]
    gw --> mgmt[AuthApiKeysFn]
    mgmt --> keys
    mgmt --> sec[HMAC secret]
    mgmt --> bus
    az --> sec
    bus -- CollectionAccessChanged --> q[[Projection queue and DLQ]]
    q --> proj[auth-collection-access]
    proj -- only writer --> projtbl[(authz-projection)]
    az -- GetItem, BatchGetItem --> projtbl
    cf[CloudFront] --> gw
    gw -- no authorizer --> reset[PasswordResetFn]
    reset --> pool[Cognito user pool]
    reset --> osec[Origin-verify secret]
    user[Browser] --> pool
    pool --> pre[pre-token-gen]
    pool --> msg[custom-message]
    pool --> jit[jit-provisioning]
    pre --> src
    jit --> src
    msg --> ssm[SSM parameter]
    seed[Service registry seeding] --> authtbl
```

The diagram shows the seven functions of the service, the four tables and two secrets they use, and
the API Gateway paths that reach them. The authorizer reads a collection's row and its ancestors'
rows from the projection and holds no access to the Collections table.

The user pool, its clients, its triggers and its WAF are deployed by `AuthStack`. The
authorizer, the `auth`, `api-keys`, `rate-limits` and `authz-projection` tables and the service
registry seeding are deployed by `ApiStack`. The policy store and its policies are deployed by `AuthorizationStack`. The
API-key function, the password-reset function and the projection consumer are deployed by
`AuthApiServiceStack`.

`ApiStack` reads the HMAC secret ARN and the web client id from SSM, so it takes no direct
dependency on `AuthStack`. `AuthApiServiceStack`
also reads the `api-keys` and `authz-projection` tables by their deterministic names and attaches its routes to the shared
REST API and authorizer through SSM.

## Functions

| Function | Code | Trigger | Notes |
|---|---|---|---|
| `custom-authorizer` | `backend/src/auth/custom_authorizer` | API Gateway REQUEST authorizer on the shared REST API. Identity source: `Authorization` header, HTTP method and path. Result cache 0 seconds. | 512 MB, 35 seconds. Layer of dependencies. Provisioned concurrency on the `live` alias. No reserved concurrency by default. |
| `AuthApiKeysFn` | `backend/src/auth/api` | API Gateway routes under `/auth`, behind the authorizer. | No provisioned concurrency. Read and write on `api-keys` and its indexes, `GetSecretValue` on the HMAC secret. |
| `auth-collection-access` | `backend/src/auth/workers/collection_access` | An SQS queue fed by an EventBridge rule on `CollectionAccessChanged` (source `media-lake.collections`). Batch of 10, at most 10 concurrent invocations, partial batch failures. | `PutItem` on `authz-projection` and nothing else on it: the only writer of the table. Failed and malformed events go to the queue's dead-letter queue. |
| `auth-projection-erasure` | `backend/src/auth/workers/tenant_erasure` | An SQS queue fed by an EventBridge rule on `TenantDeletionRequested` (source `media-lake.tenants`). One tenant per invocation, at most 2 concurrent, up to 20 deliveries before the dead-letter queue, partial batch failures. | `Query` on the `authz-projection` table's `TenantIndex` only, `BatchWriteItem` and `DeleteItem` on the table, and `PutEvents` for its acknowledgement: the only deleter of the table. |
| `PasswordResetFn` | `backend/src/auth/password_reset` | `POST` `/password-reset/request` and `/confirm`, with no authorizer. | `DescribeUserPool` on the pool and `GetSecretValue` on the origin-verify secret. |
| `pre-token-gen` | `backend/src/auth/pre_token_gen` | Cognito pre-token-generation trigger, version 2. | 1,769 MB, 35 seconds. Read-only on the Users, Permissions, config and Teams tables. |
| `custom-message` | `backend/src/auth/custom_message` | Cognito custom-message trigger. | Python 3.11, 30 seconds. `ssm:GetParameter` on the CloudFront domain parameter. |
| `jit-provisioning` | `backend/src/auth/post_authentication` | Cognito `PostConfirmation` and `PostAuthentication` triggers, deployed only when an identity provider is configured. | Writes the Users table and calls `AdminUpdateUserAttributes`. |
| Agent client secret copy | `infra/custom_resources/agents_client_secret_copy` | CloudFormation custom resource. | Copies each agent machine client's secret into its Secrets Manager secret. |

## Stores

| Store | Owner stack | Contents |
|---|---|---|
| `auth` table | `ApiStack` | Service identities, caller proofs, role tags, attribute and decision caches. See [overview](overview.md#data-model). |
| `api-keys` table | `ApiStack` | API-key records, with the indexes `HashIndex` and `TenantIndex`. |
| `rate-limits` table | `ApiStack` | Request counters. Created whether or not metering is enabled. |
| `authz-projection` table | `ApiStack` | Auth's copy of other domains' access facts: one version-stamped row per access-controlled resource. See [overview](overview.md#data-model) and [events](events.md#consumed-events). |
| HMAC secret | `AuthStack` | The key for API-key hashes. Retained when the stack is deleted. |
| Agent client secrets | `AuthStack` | One secret for each machine client. |
| Policy store | `AuthorizationStack` | The Cedar schema and the nine policies (two forbids, seven permits). |

## Related

- [Overview](overview.md)
- [Authorizer](authorizer.md)
- [Authentication strategies](strategies.md)
- [Sign-in](sign-in.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
<!-- generated:facts:end -->
