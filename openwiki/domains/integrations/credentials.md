---
type: Domain Topic
title: Integration credentials
description: How the Integrations service creates, validates, stores, masks, updates, deletes, resolves and
  reveals the credentials of an integration.
status: draft
owners:
- media-platform
sources:
- id: integrations-services
  title: backend/src/integrations/domain/services.py
  resource: ../../../backend/src/integrations/domain/services.py
- id: integrations-models
  title: backend/src/integrations/domain/models.py
  resource: ../../../backend/src/integrations/domain/models.py
- id: integrations-validation
  title: backend/src/integrations/domain/validation.py
  resource: ../../../backend/src/integrations/domain/validation.py
- id: integrations-name
  title: backend/src/integrations/domain/integration_name.py
  resource: ../../../backend/src/integrations/domain/integration_name.py
- id: integrations-secrets-gateway
  title: backend/src/integrations/infra/secrets_gateway.py
  resource: ../../../backend/src/integrations/infra/secrets_gateway.py
- id: integrations-repositories
  title: backend/src/integrations/infra/repositories.py
  resource: ../../../backend/src/integrations/infra/repositories.py
- id: integrations-routes
  title: backend/src/integrations/api/routes
  resource: ../../../backend/src/integrations/api/routes
- id: integration-bindings
  title: backend/src/pipelines/workers/deploy_pipeline/integration_bindings.py
  resource: ../../../backend/src/pipelines/workers/deploy_pipeline/integration_bindings.py
---

# Integration credentials

## Overview

An integration is one record in the `integrations` table and one secret in Secrets Manager. The
record describes the connection: its name, type, authentication method, status and rules. The
secret holds the credential values. This page describes how the service creates and validates
both, what each route does with them, and who may read them. Rotation is in [rotation](rotation.md).

## Rules and behaviour

### Types and authentication methods

An integration has one type and one authentication method. The type says what the connection is
for; the method says how its secret authenticates.

| Type | Use |
|---|---|
| `inference_provider` | A model provider. |
| `search_provider` | A search provider. |
| `storage_connector` | A storage system. |
| `pipeline_node` | A credential a pipeline node uses. |
| `secure_value` | A sensitive value that authenticates to nothing, such as a salt, a signing key or a private webhook URL. |
| `notification_channel` | A notification destination. |
| `custom` | Anything else. |

A `secure_value` integration must use the `opaque` method, and the `opaque` method is valid only for
a `secure_value` integration. The service refuses any other pairing with `VALIDATION_ERROR`.

Each method has a fixed credential schema. A missing or empty required field, or a field outside
the schema, is refused.

| Method | Required fields | Optional fields |
|---|---|---|
| `basic_auth` | `username`, `password` | None |
| `api_key` | `apiKey` | `headerName`, `headerPrefix` |
| `aws_iam_role` | `roleArn` | `externalId`, `sessionDuration` |
| `oauth2_client_credentials` | `clientId`, `clientSecret`, `tokenUrl` | `scopes`, `audience`, `endpoint` |
| `oauth2_authorization_code` | `clientId`, `clientSecret`, `authorizationUrl`, `tokenUrl` | `redirectUri`, `scopes` |

The tokens (`accessToken`, `refreshToken`, `tokenExpiresAt`) of an `oauth2_authorization_code` secret are written by the [sign-in](oauth-sign-in.md) and the token refresh worker. The schema refuses them as input, and a rotation of the client credentials carries them over when `clientId` is unchanged.
| `opaque` | `value` | None |

### Provider rules

A provider adds rules on top of the method schema. The provider name is compared without regard to
case.

| Provider | Rules |
|---|---|
| `tams` | The method must be `oauth2_client_credentials`, and `endpoint` and `scopes` must be present. |
| `box` | The method must be `oauth2_authorization_code`. The person enters `clientId` and `clientSecret` only, plus the optional `webhookSigningKeyPrimary` and `webhookSigningKeySecondary` (masked like other secrets; an empty one is dropped). The service stores Box's `authorizationUrl`, `tokenUrl` and `scopes` (`root_readwrite manage_webhook`); a typed one is refused. |
| `huggingface` | The method must be `api_key`. The credential holds `apiKey` and nothing else. The key must be `hf_` followed by at least 30 letters and digits. The error never echoes the value. |

Other provider names add no rules.

### Validation

Every request that carries credentials (create, update and rotate) runs the same checks, in this
order: the method schema, the provider rules, and the URL check. Create also checks the type and
method pairing first. The node type and allowed host checks follow on create and update. All of
them run before anything is written, so a refused request leaves no secret behind.

The URL check applies to the credential fields `tokenUrl`, `authorizationUrl` and `endpoint`:

- The value must be a string. An empty value is left to the schema check.
- The scheme must be `https` and the URL must have a host name.
- A literal IP address is checked directly. A host name is resolved, and every A and AAAA record
  must be public. One non-public record rejects the host name.
- Blocked addresses are the private IPv4 ranges, loopback, link-local, `0.0.0.0/8`, the shared
  address space `100.64.0.0/10`, the IPv6 loopback, unspecified, unique-local and link-local
  ranges, IPv4-mapped and translated addresses, and any address that the Python standard library
  reports as private, reserved, multicast or unspecified.
- A URL that cannot be parsed is refused with a validation error.

A validation failure returns `400 VALIDATION_ERROR` with the reason as the message.

### Node types and allowed hosts

An integration may list `nodeTypes` and `allowedHosts`, up to 20 each.

- A node type is a pipeline node id in kebab-case: lowercase letters, digits and hyphens, at most 64
  characters, starting with a letter or digit. Values are lowercased, trimmed and deduplicated in
  order.
- An allowed host is a host name such as `api.example.com`, or a wildcard such as `*.example.com`.
  A scheme, port, path, IP literal, or a bare `*` is refused. Values are lowercased, a trailing dot
  is removed, and duplicates are dropped.

The service stores and returns both lists but does not enforce them. The Pipelines deploy step
refuses a binding when the integration lists node types and the node's type is not among them, and
when the hosts of the node's manifest and the integration's allowed hosts do not overlap. A node
field with `credential_scope: node_type`, such as the HTTP Request node, can bind only an
integration that lists the node's type. When such an integration lists no allowed host, its
credential can go to any host the step calls. The node middleware then enforces the resulting host
binding on every request.

### Create

`POST /integrations` creates an integration. The handler requires `integrations:create` in
addition to the edge check. The service then:

1. Validates the request as described above.
2. Counts the tenant's records and refuses at 500 with `429 LIMIT_EXCEEDED`.
3. Settles the name. An explicit `name` that already exists for the tenant returns `409
   INTEGRATION_NAME_CONFLICT`. Without a `name`, the service derives one from `displayName`.
4. Creates the secret, generates the integration id and writes the record with status `active`,
   version `1` and unknown health.
5. Publishes `IntegrationCreated` and writes an `integration_created` audit row.

A request must carry a `name` or a `displayName`. The derived name is the display name lowercased,
with each run of characters other than letters and digits replaced by one hyphen and no leading or
trailing hyphen, cut to 100 characters. A display name with no usable character becomes
`integration`. When the name is taken, the service appends `-2`, `-3` and so on until it is free.

The response has status 201 and carries the record with masked credentials.

The name check reads the name index before the write and the write does not condition on the name,
so two simultaneous creates of the same explicit name can both succeed. The secret is created
before the record; a failed record write leaves the secret in place, recorded for teardown.

### Secret storage

The secret is named `{stackPrefix}/{tenantId}/integration/{integrationId}` and holds the credential
object as JSON. The secrets gateway needs `STACK_PREFIX`, or both `RESOURCE_PREFIX` and `ENVIRONMENT`, and
fails to initialise without them, because a wrong prefix would place secrets where nothing can read
them.

Tags are the deployment tags, then `tenant_id`, `integration_id` and, when known,
`integration_type`. If Secrets Manager rejects the tag set, the service retries once with the
identity tags `tenant_id` and `integration_id` only. A rejection of an identity tag, or of the
retry, fails the create. When `INTEGRATIONS_CMK_ARN` is set, the secret is encrypted with that key.
Each secret is registered in the runtime registry for teardown. Deleting an integration does not
remove the registry row, because the secret still exists during its recovery window.

### Masking

Responses that carry credentials show a masked copy. A secret value shorter than 8 characters, and
an empty value, becomes `********`. A longer value becomes `********` followed by its last three
characters. If the secret cannot be read, `credentials` is an empty object.

### Read and list

`GET /integrations/{integrationId}` returns the record with masked credentials, and `404 NOT_FOUND`
(not `INTEGRATION_NOT_FOUND`) for a missing or deleted integration. The record includes `secretArn`, `secretVersion`, `status`,
`health`, `rotationConfig`, `scope`, `teamId`, `shares`, `version` and the timestamps.

`GET /integrations` lists the tenant's records through the type index, 20 per page by default and
100 at most, with an opaque `cursor`. The `type` parameter matches the type prefix of the index
key. Deleted records are removed and the `status` filter is applied after each page is read, so a
page can come back short or empty while later pages still hold matches. A caller follows `cursor`
until `hasMore` is false. List items carry no credentials. List items, read responses and create responses also
carry an `id` that equals `integrationId`.

The record's `health` field is stored as `unknown` at creation. No route or worker in the service
updates it.

### Update

`PATCH /integrations/{integrationId}` changes `displayName`, `description`, `tags`, `nodeTypes`,
`allowedHosts`, `rotationConfig` and `credentials`. The body must carry the `version` the caller
read. The name, type, method and provider cannot change. The service:

1. Loads the record. A missing or deleted record returns `404 INTEGRATION_NOT_FOUND`.
2. Validates new credentials against the stored method and provider.
3. Writes the metadata with a version condition, which also raises the version by one. A mismatch
   returns `409 CONFLICT` and changes nothing.
4. Clears the cached resolution of the integration when node types or allowed hosts changed.
5. Sends new credentials through the rotation path described in [rotation](rotation.md), which
   locks, versions the secret, writes an audit row and publishes `CredentialRotated`.
6. Publishes `IntegrationUpdated` with the changed field names, and writes an
   `integration_updated` audit row.

A rotation that fails at step 5, for example `ROTATION_IN_PROGRESS`, leaves the metadata of step 3
written. A `rotationConfig` in the request replaces the schedule, and the service recomputes its
dates.

### Delete

`DELETE /integrations/{integrationId}` soft-deletes the integration.

1. The route asks the Models service for its inference providers, with a signed request that has a
   10-second timeout, and keeps those whose `credentialRef` is this integration id. Any match
   returns `409 INTEGRATION_IN_USE` with the providers as `details`. If the platform API address is
   not configured, or the call fails, the check returns no providers and the delete proceeds.
2. The service loads the record and returns `404` when it does not exist.
3. It sets the status to `deleted` with a version condition (`409 CONFLICT` on mismatch).
4. It schedules the secret for deletion with a 30-day recovery window.
5. It publishes `IntegrationDeleted` and writes an `integration_deleted` audit row.

The response carries `integrationId` and `deleted: true`. The record stays in the table. The name stays reserved in the name index, so the same name cannot
be created again, and the record keeps counting toward the 500 limit. The service does not check the
status of the record before it deletes, so a second delete of a deleted record runs the same steps.

### Test

`POST /integrations/{integrationId}/test` reads the stored secret by ARN and reports whether the
read succeeded. It does not contact the external system, so a result of `success` means only that
the credential is readable. The response carries `status` (`success` or `failure`), `latencyMs`,
`message` and `testedAt`. Every test writes a `connection_tested` audit row. A missing record returns
`404`. A `box` integration has a probe: it asks Box for the current user (`users/me`) with the stored access token and checks that the sign-in requests the scopes the stated purpose needs. It never refreshes the token. An integration nobody has signed in to answers `NOT_SIGNED_IN`; a refused token answers `AUTH_REFUSED`. The purpose `webhook_signing` (a Box connector in webhook mode) also asks that at least one of `webhookSigningKeyPrimary` and `webhookSigningKeySecondary` is stored and non-blank, before any call to Box: without one the test fails with `WEBHOOK_KEY_MISSING`. The answer says whether a key is stored, never the key; the sign-in must also request `manage_webhook`.

### Resolve

Consuming services exchange an integration for its secret ARN instead of reading the record.

- `POST /integrations/{integrationId}/resolve` resolves by id.
- `POST /integrations/resolve` resolves by `integrationName`, from 1 to 100 characters.

Both return `integrationId`, `secretArn`, `authMethod`, `status`, `versionStage` (`AWSCURRENT`),
`provider`, `nodeTypes` and `allowedHosts`, and never the secret value. A user caller resolves
within its own tenant. A service caller names the tenant in the signed `X-Tenant-ID` header, and a
missing tenant returns `400 VALIDATION_ERROR`.

Only `active` and `rotating` integrations resolve. A rotating integration resolves because the
ARN does not change during a rotation and `AWSCURRENT` always holds a complete value. Any other
status returns `400 INTEGRATION_NOT_ACTIVE`, and an unknown id or name returns `404`.

Each function instance keeps resolved results in memory for 15 minutes, keyed by tenant and id, or
by tenant and name. A rotation, and a change of node types or allowed hosts, clears the entries for
that integration in the instance that handled the change. Deleting an integration does not clear
them, and other warm instances keep their entries until they expire. A warm instance can therefore
resolve a deleted or revoked integration for up to 15 minutes. Every resolution, including a cache
hit, writes a `credential_accessed` audit row with the caller as `service:{principalId}` or the
user id.

### Reveal

`POST /integrations/{integrationId}/reveal` returns the secret value in cleartext, for external
clients that cannot read Secrets Manager. The route runs these checks in order:

1. The tenant must be known (`400 VALIDATION_ERROR`).
2. The caller must hold `integrations.credentials:reveal` explicitly in its permission list. A
   wildcard permission does not satisfy this check. Otherwise the route returns `403 FORBIDDEN`
   and writes a failure audit row.
3. The integration must exist and not be deleted (`404 INTEGRATION_NOT_FOUND`).
4. Its status must be `active` (`400 INTEGRATION_NOT_ACTIVE`). A `rotating` integration is
   refused.
5. The secret must be readable (`502 CREDENTIAL_UNAVAILABLE`).

After the tenant check, the route writes a `credential_accessed` audit row for every outcome, with
`access: reveal` and `cleartext: true` in its metadata, and writes the success row before it returns
the value. A
success returns `integrationId`, `authMethod`, `provider`, `value` (the credential object) and
`revealedAt`. The route logs a warning that names the caller.

### Audit

Each integration has an audit trail in the table.

| Action | Written by |
|---|---|
| `integration_created`, `integration_updated`, `integration_deleted` | Create, update and delete. |
| `credential_rotated` | Rotation. |
| `credential_accessed` | Resolve and reveal. |
| `connection_tested` | Test. |

`GET /integrations/{integrationId}/audit` and `GET /integrations/audit` return the rows newest
first, 50 per page by default and 100 at most. A row carries the action, the caller, the result and
the timestamp, and optional metadata such as `changed_fields`. Rows expire 180 days after they are
written. The route does not check that the integration exists, so an unknown id returns an empty page.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> active: create
    active --> rotating: rotation lock
    rotating --> active: rotation ends
    active --> deleted: delete
    rotating --> deleted: delete
```

The diagram shows the statuses that the service's own routes set. A rotation that fails restores
the status the integration had before the attempt, except that a status of `rotating` is restored
as `active`.

| Status | Set by | Resolves | Reveals |
|---|---|---|---|
| `active` | Create, and a successful rotation | Yes | Yes |
| `rotating` | The rotation lock | Yes | No |
| `deleted` | Delete | No | No |
| `revoked` | No route in the service | No | No |
| `pending`, `inactive`, `expired`, `failed` | No route in the service | No | No |

A record can hold a status that the service does not set, for example when an operator edits the
table. The token refresh worker also skips every integration that is not `active`.

## Interfaces

| Route | Purpose |
|---|---|
| `POST /integrations` | Create. |
| `GET /integrations`, `GET /integrations/{integrationId}` | List and read. |
| `PATCH /integrations/{integrationId}` | Update. |
| `DELETE /integrations/{integrationId}` | Delete. |
| `POST /integrations/{integrationId}/test` | Test. |
| `POST /integrations/{integrationId}/resolve`, `POST /integrations/resolve` | Resolve. |
| `POST /integrations/{integrationId}/reveal` | Reveal. |
| `GET /integrations/{integrationId}/audit`, `GET /integrations/audit` | Audit. |

Events: `IntegrationCreated`, `IntegrationUpdated` and `IntegrationDeleted`. See [events](events.md)
and [API](api.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `VALIDATION_ERROR` | 400 | A schema, pairing, provider, URL, node type or allowed host check failed, the body is invalid, or a resolve or reveal has no tenant. |
| `FORBIDDEN` | 403 | The caller lacks `integrations:create` on create, or an explicit `integrations.credentials:reveal` on reveal. |
| `INTEGRATION_NOT_FOUND` | 404 | The record is missing or deleted, on update, delete, rotate, test, resolve and reveal. |
| `NOT_FOUND` | 404 | The record is missing or deleted, on read. |
| `INTEGRATION_NAME_CONFLICT` | 409 | An explicit name already exists for the tenant. |
| `CONFLICT` | 409 | The `version` does not match the stored version. |
| `INTEGRATION_IN_USE` | 409 | An inference provider references the integration. |
| `LIMIT_EXCEEDED` | 429 | The tenant holds 500 records. |
| `INTEGRATION_NOT_ACTIVE` | 400 | Resolve or reveal of an integration whose status does not allow it. |
| `CREDENTIAL_UNAVAILABLE` | 502 | Reveal could not read the secret. |

`ROTATION_IN_PROGRESS` and the `409 INTEGRATION_NOT_ACTIVE` of a revoked integration are described
in [rotation](rotation.md).

## Limits

| Limit | Value |
|---|---|
| Integrations per tenant | 500 |
| `name` | 100 characters |
| `displayName` | 255 characters |
| `description` | 500 characters |
| `tags`, `nodeTypes`, `allowedHosts` | 20 entries each |
| List page size | 20 by default, 100 at most |
| Audit page size | 50 by default, 100 at most |
| Audit retention | 180 days |
| Secret recovery window | 30 days |
| Resolution cache | 15 minutes per function instance |
| Provider reference check | 10-second timeout |

## Related

- [Overview](overview.md)
- [Rotation](rotation.md)
- [Events](events.md)
- [API](api.md)
- [Models](../models/overview.md)
- [Pipelines](../pipelines/overview.md)
