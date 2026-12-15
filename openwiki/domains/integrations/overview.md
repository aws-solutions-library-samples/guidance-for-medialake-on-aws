---
type: Domain Overview
id: domain-integrations
title: Integrations
description: The Integrations service stores the credentials Media Lake uses to reach external systems,
  controls who can resolve them, and registers the external state machines a pipeline may start.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-integrations
sources:
- id: backend-src-integrations
  title: backend/src/integrations
  resource: ../../../backend/src/integrations
- id: integrations-stack
  title: infra/stacks/integration_service_stack.py
  resource: ../../../infra/stacks/integration_service_stack.py
- id: integrations-construct
  title: infra/constructs/domain/integration_service.py
  resource: ../../../infra/constructs/domain/integration_service.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: deploy-config-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
- id: integration-bindings
  title: backend/src/pipelines/workers/deploy_pipeline/integration_bindings.py
  resource: ../../../backend/src/pipelines/workers/deploy_pipeline/integration_bindings.py
- id: node-credentials
  title: layers/node-middleware-python/python/medialake_node_core/credentials.py
  resource: ../../../layers/node-middleware-python/python/medialake_node_core/credentials.py
---

# Integrations

## Purpose

The Integrations service holds the secrets that Media Lake needs to call systems it does not own:
API keys, basic-auth logins, OAuth client credentials, IAM role references and opaque secure
values. It stores each secret in AWS Secrets Manager, keeps a tenant-scoped record that describes
it, and answers other services with the secret's ARN, never with the value. It also keeps the
registry of external Step Functions state machines that a pipeline step may start.

## Responsibilities

The service owns:

- integration records and their lifecycle: create, read, list, update and soft delete;
- the secret that belongs to each record, including its tags, encryption key and versions;
- credential schema validation per authentication method, and masking of secrets in responses;
- credential rotation, the rotation schedule, and the reminders that schedule produces;
- refresh of OAuth tokens that expire;
- resolution of an integration id or name to a secret ARN for consuming services, and the audit
  trail of every resolution;
- the registry of external state machines, and the IAM role that lets pipelines start them.

It does not own:

| Concern | Owner |
|---|---|
| Deciding which integration a pipeline node may bind, and injecting the binding | [Pipelines](../pipelines/overview.md), at deploy time |
| Enforcing the allowed hosts of a credential on each outbound request | The node middleware, see [node middleware](../../concepts/node-middleware.md) |
| Calling a model provider with a credential | [Models](../models/overview.md) |
| The permission names and who holds them | [Permissions](../permissions/overview.md) and [Auth](../auth/overview.md) |
| Storing the audit trail of every platform event | [Audit](../audit/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Integration | One connection to an external system: a record in the `integrations` table plus one secret. |
| Type | What the integration is for: `inference_provider`, `search_provider`, `storage_connector`, `pipeline_node`, `secure_value`, `notification_channel` or `custom`. |
| Authentication method | How the secret authenticates: `basic_auth`, `api_key`, `oauth2_client_credentials`, `oauth2_authorization_code`, `aws_iam_role` or `opaque`. |
| Provider | An optional label such as `tams` or `huggingface` that adds provider-specific credential rules. |
| Name | The stable technical key of an integration, unique within a tenant, by which a consumer resolves it. |
| Display name | The label people read. The service derives the name from it when the caller sends none. |
| Secret ARN | The address of the integration's secret in Secrets Manager. It does not change when the secret rotates. |
| Resolve | Exchange an integration id or name for its secret ARN, status, authentication method and bindings. |
| Reveal | Return the secret value in cleartext. A separate route with its own permission. |
| Node types and allowed hosts | Optional rules that say which pipeline nodes may bind the integration and which hosts its credential may reach. |
| Rotation | Writing a new version of the secret. The previous version becomes `AWSPREVIOUS`. |
| External state machine target | A registered Step Functions state machine, in this account or another, that a pipeline step may start. |
| Invoker role | The single IAM role per deployment that pipeline roles assume to start registered state machines. |

See [credentials](credentials.md), [rotation](rotation.md) and [external state machine targets](sfn-targets.md).

## Architecture

```mermaid
flowchart LR
    users[Web application and API clients] --> gw[API Gateway]
    pipelines[Pipelines deploy worker] -- resolve, ensure --> gw
    models[Models service] -- read, resolve --> gw
    nodes[Nodes service] -- candidates --> gw
    gw --> api[Integrations API function]
    api --> table[(integrations table)]
    api --> sm[(Secrets Manager)]
    api --> iam[IAM invoker role]
    api --> sfn[Step Functions]
    api --> bus{{Event bus}}
    refreshq[[token refresh queue]] --> refresh[Token refresh worker]
    refresh --> table
    refresh --> sm
    refresh --> bus
    schedule[Daily schedule] --> reminder[Rotation reminder worker]
    reminder --> table
    reminder --> bus
```

The diagram shows the callers of the API function, the stores it writes, the two workers, and the
event bus that receives the events of all three functions.

One Lambda function serves every route under `/integrations`. Two workers run beside it: an SQS
consumer that refreshes OAuth tokens and a daily scheduled function that publishes rotation
reminders. See [architecture](architecture.md).

## Data model

```mermaid
erDiagram
    INTEGRATION ||--o{ AUDIT_RECORD : "is audited by"
    INTEGRATION ||--|| SECRET : "references"
    SFN_TARGET }o--|| INVOKER_ROLE : "is startable through"

    INTEGRATION {
        string partition_key "TENANT#tenantId#INTEGRATION#integrationId"
        string sort_key "METADATA"
        string name
        string type
        string auth_method
        string secret_arn
        string status
        int version
    }
    AUDIT_RECORD {
        string partition_key "TENANT#tenantId#INTEGRATION_AUDIT#integrationId"
        string sort_key "AUDIT#timestamp#auditId"
        string action
        string performed_by
        string result
        int ttl
    }
    SFN_TARGET {
        string partition_key "TENANT#tenantId#SFN_TARGET#targetId"
        string sort_key "METADATA"
        string state_machine_arn
        string role_arn
        string status
        string registration_mode
    }
    SECRET {
        string name "stackPrefix/tenantId/integration/integrationId"
        string tags "tenant_id, integration_id"
    }
    INVOKER_ROLE {
        string name "stackPrefix-ext-sfn-invoker"
    }
```

The diagram shows the integration records, audit rows and state machine target registrations in the `integrations` table, the secret each integration
references, and the invoker role that the registered state machines share.

The table holds integration records, audit rows, state machine target registrations and runtime registry rows. All of them live in one DynamoDB table, `integrations`, and every key starts with the
tenant. Secret values live only in Secrets Manager. The table has three global secondary indexes:

| Index | Partition key | Sort key | Serves |
|---|---|---|---|
| `GSI1` | `TENANT#{tenantId}#INTEGRATIONS` | `TYPE#{type}#NAME#{name}` | Listing a tenant's integrations, optionally by type. Target registrations use `TENANT#{tenantId}#SFN_TARGETS` and `NAME#{name}`. |
| `GSI2` | `TENANT#{tenantId}#INTEGRATION_NAME#{name}` | `INTEGRATION#{integrationId}` | Resolving an integration by name. |
| `GSI3` | `TENANT#{tenantId}#AUDIT_LOG` | `TS#{timestamp}` | The tenant-wide audit listing. |

Retention and deletion:

- An integration is never removed from the table by a route. A delete sets the status to `deleted`
  and schedules the secret for deletion with a 30-day recovery window.
- Audit rows carry a `ttl` attribute set 180 days after the write, and the table's time-to-live
  attribute is `ttl`.
- The table has point-in-time recovery and a stream with new and old images.
- Each secret and the invoker role are also recorded in the platform runtime registry, in the same
  table, so that tenant teardown can delete them. See [deprovision](../deprovision/overview.md).

Other services read the records only through the API. The Pipelines deploy worker and the Models
service call the resolve and read routes; the Nodes service calls the state machine candidate list.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/integrations` | [API](api.md) |
| Events | [Events](events.md) |
| Integration lifecycle, validation and resolution | [Credentials](credentials.md) |
| Rotation, reminders and OAuth token refresh | [Rotation](rotation.md) |
| External state machine registry | [External state machine targets](sfn-targets.md) |
| Error codes | The error tables in each topic page |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

The edge authorizer requires one permission per route:

| Route | Permission |
|---|---|
| `GET /integrations` | `integrations:list` |
| `POST /integrations` | `integrations:create`, checked again inside the handler |
| `GET /integrations/{id}` | `integrations:read` |
| `PATCH /integrations/{id}` | `integrations:update` |
| `DELETE /integrations/{id}` | `integrations:delete` |
| `POST /integrations/{id}/test` | `integrations:test` |
| `POST /integrations/{id}/rotate` | `integrations:rotate` |
| `POST /integrations/{id}/oauth/authorize` and `POST /integrations/oauth/complete` | `integrations:update`, checked again inside the handler |
| `GET /integrations/{id}/audit` | `integrations.audit:read` |
| `GET /integrations/audit` | `integrations.audit:list` |
| `POST /integrations/{id}/resolve` and `POST /integrations/resolve` | `integrations.credentials:resolve` |
| `POST /integrations/{id}/reveal` | `integrations.credentials:reveal`, checked again inside the handler |
| `GET /integrations/sfn-targets` and `GET /integrations/sfn-targets/candidates` | `integrations:list` |
| `GET /integrations/sfn-targets/{id}` | `integrations:read` |
| `POST /integrations/sfn-targets` | `integrations:create` |
| `POST /integrations/sfn-targets/ensure` | `integrations.sfntargets:ensure` |
| `DELETE /integrations/sfn-targets/{id}` | `integrations:delete` |
| `GET` `/integrations/health` | `platform.observability:read` |

`GET` `/integrations/health` is registered by the shared health helper rather than by a route
module. It probes the `integrations` table and reports the result in the platform health format.

## Configuration

Deploy-time settings:

| Setting | Where | Default | Effect |
|---|---|---|---|
| `integrations_cmk_arn` | Per-environment block of the deployment configuration | Empty | A customer-managed KMS key ARN. Empty means Secrets Manager uses the AWS-managed `aws/secretsmanager` key. |
| `integrations.cmk_arn` | Merged configuration section | Empty | The same key after configuration layers merge. A malformed ARN is rejected when the configuration loads. |
| Operator `tags` | Deployment configuration | None | Applied to every secret the service creates, beside the identity tags. |

When a key is set, the API function, the token refresh worker and the Models service receive `kms:Decrypt`,
`kms:DescribeKey`, `kms:GenerateDataKey` and `kms:GenerateDataKeyWithoutPlaintext` on that key,
conditioned on `kms:ViaService` for Secrets Manager. The key's own policy must allow the account's
roles, or credential storage fails.

Function environment variables:

| Variable | Function | Meaning |
|---|---|---|
| `INTEGRATIONS_TABLE_NAME` | All three | The table name. |
| `STACK_PREFIX` | API, token refresh | `{resourcePrefix}-{environment}`; the first segment of every secret path and the prefix of the invoker role. |
| `INTEGRATION_RESOURCE_TAGS` | API | JSON object of deployment tags applied to each new secret. |
| `INTEGRATIONS_CMK_ARN` | API, token refresh | The key ARN above. |
| `PLATFORM_API_BASE_URL` | API | Base address of the platform REST API, used by the delete check. |
| `TOKEN_REFRESH_QUEUE_URL` | API | The token refresh queue address. |
| `EXT_SFN_INVOKER_BOUNDARY_ARN` | API | The permissions boundary attached to the invoker role when the service creates it. |

## Dependencies

| Calls | For |
|---|---|
| Secrets Manager | Creating, reading, versioning and scheduling deletion of secrets. |
| DynamoDB | Integration records, audit rows, target registrations and the runtime registry. |
| EventBridge | Publishing events. |
| IAM | Creating the invoker role and writing its inline policy. |
| Step Functions | Listing the state machines in the account. |
| KMS | The optional customer-managed key, through Secrets Manager. |
| Models API | Listing inference providers before an integration is deleted. See [credentials](credentials.md#delete). |
| An OAuth token endpoint | Refreshing a token, from the token refresh worker. |

| Called by | For |
|---|---|
| The web application | Every user-facing integration operation. |
| The Pipelines deploy worker | Resolving each bound integration, and ensuring a state machine registration. |
| The Models service | Reading an integration record to find its secret ARN. |
| The Templates service | Listing the tenant's integrations with `GET /integrations` to match template bindings. |
| The Nodes service | Listing candidate state machines and registered targets for the node configuration picker. |
| Pipeline nodes at run time | Reading the secret directly with the ARN the deploy step injected. |

## Security and tenancy

- Every key in the table starts with the tenant, and every read and write takes the tenant from the
  authenticated request context. Service callers name the tenant in the signed `X-Tenant-ID`
  header.
- Secrets live at `{stackPrefix}/{tenantId}/integration/{integrationId}` and carry the tags
  `tenant_id`, `integration_id` and `integration_type`, beside the deployment tags. Consumer IAM
  policies key on the `tenant_id` tag. If Secrets Manager rejects a tag, the service retries with
  the identity tags only, and a rejected identity tag fails the create.
- Responses mask secret values. Resolution returns an ARN, never a value. Only `POST /integrations/{id}/reveal` returns a value, and only to a caller that holds
  `integrations.credentials:reveal` explicitly; a wildcard permission does not satisfy it.
- The API function does not log request events, so a request body that carries a credential is not
  written to its log group.
- URL fields in credentials must be HTTPS and must resolve only to public addresses. See
  [credentials](credentials.md#validation).
- The API function can create and manage only roles whose name starts with
  `{stackPrefix}-ext-sfn-invoker`. A permissions boundary caps the role at starting, describing
  and stopping Step Functions executions. See [external state machine targets](sfn-targets.md).
- Every resolution, reveal, rotation, test and lifecycle change made through the API writes an audit row. A token refresh writes none. Each record stores
  `scope`, `team_id` and `shares`. Every record has the scope `tenant`, which makes it visible to
  its whole tenant, and no route sets or enforces the narrower scopes.

## Limits

| Limit | Value | Reference |
|---|---|---|
| Integrations per tenant | 500, counted over every record in the tenant's list index, deleted ones included | [Credentials](credentials.md) |
| Name | 100 characters | [Credentials](credentials.md) |
| Display name | 255 characters | [Credentials](credentials.md) |
| Description | 500 characters | [Credentials](credentials.md) |
| Tags, node types, allowed hosts | 20 each | [Credentials](credentials.md) |
| List page size | 20 by default, 100 at most | [Credentials](credentials.md) |
| Audit page size | 50 by default, 100 at most | [Credentials](credentials.md) |
| Audit retention | 180 days | [Credentials](credentials.md) |
| Secret recovery window after delete | 30 days | [Credentials](credentials.md) |
| In-memory resolution cache | 15 minutes per function instance | [Credentials](credentials.md) |
| Rotation interval | 1 to 365 days, 90 by default | [Rotation](rotation.md) |
| Token refresh buffer | 5 minutes before expiry | [Rotation](rotation.md) |
| Token refresh lock | 30 seconds | [Rotation](rotation.md) |
| API function | 512 MB, 30 seconds | [Architecture](architecture.md) |
| Workers | 1,024 MB, 5 minutes | [Architecture](architecture.md) |

## Operations

- The token refresh queue has a dead-letter queue with a depth alarm that publishes to the platform
  alarm topic.
- The workers publish CloudWatch metrics: `RotationRemindersSent`, `RotationRemindersSkipped`,
  `IntegrationsScanned`, `TokensRefreshed`, `TokensSkipped`, `TokensFailed`, `TokensDegraded` and
  `BatchItemFailures`.
- `GET` `/integrations/health` reports the state of the table.
- A failed attempt to record the invoker role or a secret for teardown is logged and does not fail
  the request.
- A failed invoker policy sync is logged with the message `Could not sync the external SFN invoker
  policy; the registration stands`. Saving the registration again repeats the sync.

## Related

- [Credentials](credentials.md)
- [Rotation](rotation.md)
- [External state machine targets](sfn-targets.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Domain layering](../../concepts/domain-layering.md)
- [API runtime](../../concepts/api-runtime.md)
- [Tenancy](../../concepts/tenancy.md)
- [Node middleware](../../concepts/node-middleware.md)
