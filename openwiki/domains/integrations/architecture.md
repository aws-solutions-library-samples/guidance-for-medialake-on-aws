---
type: Domain Reference
title: Integrations architecture
description: The components of the Integrations service, what triggers each function, the stores it uses, its
  IAM boundary, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:IntegrationServiceStack
- domain-layer:domain-integrations
sources:
- id: integrations-stack
  title: infra/stacks/integration_service_stack.py
  resource: ../../../infra/stacks/integration_service_stack.py
- id: integrations-construct
  title: infra/constructs/domain/integration_service.py
  resource: ../../../infra/constructs/domain/integration_service.py
- id: integrations-constants
  title: infra/constants/_services/integration.py
  resource: ../../../infra/constants/_services/integration.py
- id: integrations-api-handler
  title: backend/src/integrations/api/handler.py
  resource: ../../../backend/src/integrations/api/handler.py
- id: integrations-workers
  title: backend/src/integrations/workers
  resource: ../../../backend/src/integrations/workers
- id: integrations-domain-layer
  title: layers/domain-integrations/pyproject.toml
  resource: ../../../layers/domain-integrations/pyproject.toml
- id: lambda-profiles
  title: infra/constructs/compute/lambda_profiles.py
  resource: ../../../infra/constructs/compute/lambda_profiles.py
- id: api-gateway-constants
  title: infra/constants/_infrastructure.py
  resource: ../../../infra/constants/_infrastructure.py
provenance:
  extracted:
  - '20 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '7 event class(es) defined in domain/events.py; 4 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class, injected_publisher, private_publish_helper, custom_event_publisher.'
  - '3 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Integrations service.
---

# Integrations architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw -- /integrations --> api[Integrations API function]
    api --> table[(integrations table)]
    api --> sm[(Secrets Manager)]
    api --> iam[Invoker role in IAM]
    api --> sfn[Step Functions listing]
    api --> bus{{Event bus}}
    api -. send permission .-> queue[[integration-token-refresh queue]]
    queue --> refresh[Token refresh worker]
    queue -. failures .-> dlq[[Dead-letter queue]]
    refresh --> table
    refresh --> sm
    refresh --> bus
    refreshschedule[5-minute schedule] --> scheduler[Token refresh scheduler]
    scheduler -- due tokens, GSI4 --> table
    scheduler --> queue
    schedule[Daily schedule] --> reminder[Rotation reminder worker]
    reminder --> table
    reminder --> bus
```

The diagram shows the API function, the stores and AWS services it calls, the queue that feeds the
token refresh worker, and the schedule that starts the rotation reminder worker.

`IntegrationServiceStack` deploys the service. It looks up the shared REST API, the authorizer and
the domain layer through SSM parameters, and depends on the validation, API, layer build and data
plane stacks. The `IntegrationService` construct creates the table, the queue, the three functions
and their IAM grants, and an SSM parameter that holds the API function ARN.

The functions share one domain layer, `domain-integrations`, built from `backend/src/integrations/domain`
and `backend/src/integrations/infra`. Each function's own bundle excludes those two directories.

## Functions

| Function | Code | Memory and timeout | Trigger |
|---|---|---|---|
| Integrations API | `backend/src/integrations/api` | 512 MB, 30 seconds | API Gateway, all methods under `/integrations` and `/integrations/{proxy+}` |
| Token refresh worker | `backend/src/integrations/workers/token_refresh` | 1,024 MB, 5 minutes | The `integration-token-refresh` queue, batch size 1 |
| Rotation reminder worker | `backend/src/integrations/workers/rotation_reminder` | 1,024 MB, 5 minutes | An EventBridge schedule, once a day |
| Token refresh scheduler | `backend/src/integrations/workers/token_refresh_scheduler` | 1,024 MB, 5 minutes | An EventBridge schedule, every 5 minutes |

The queue has a visibility timeout of 6 minutes and a dead-letter queue with a depth alarm that
publishes to the platform alarm topic.

## Stores

| Store | Contents |
|---|---|
| `integrations` DynamoDB table | Integration records, audit rows, state machine target registrations, and runtime registry rows. On-demand capacity, `ttl` attribute, point-in-time recovery, and a stream with new and old images. |
| Secrets Manager | One secret per integration, named `{stackPrefix}/{tenantId}/integration/{integrationId}`. |
| IAM | The role `{stackPrefix}-ext-sfn-invoker` and its inline policy `ExternalSfnInvokerPolicy`. |

The table's keys and indexes are in [overview](overview.md#data-model).

## IAM boundary

| Function | Grant |
|---|---|
| API | Read and write on the table and query on its indexes. The table also holds pending OAuth sign-ins (see [OAuth sign-in](oauth-sign-in.md)). |
| API | `secretsmanager` create, get, put, update, delete, describe and tag on secrets under `{prefix}-{environment}/*/integration/*`. |
| API | `events:PutEvents` on the event bus, and `sqs:SendMessage` on the token refresh queue. |
| API | `execute-api:Invoke` on the platform REST API, for the provider reference check on delete. |
| API | `states:ListStateMachines` on every resource, because the call enumerates what exists. |
| API | `iam:CreateRole` on roles named `{prefix}-{environment}-ext-sfn-invoker*`, only when the request carries the invoker boundary. |
| API | `iam:GetRole`, `iam:TagRole`, `iam:PutRolePolicy`, `iam:DeleteRolePolicy` and `iam:GetRolePolicy` on the same role names. |
| Token refresh worker | Read and write on the table, query on its indexes, get, put and update on integration secrets, and `events:PutEvents`. |
| Token refresh scheduler | `dynamodb:Query` on index `GSI4` only, and `sqs:SendMessage` on the token refresh queue. |
| Rotation reminder worker | Read on the table, query on its indexes, and `events:PutEvents`. |
| API and token refresh worker | When a customer-managed key is set, use of that key through Secrets Manager only. |

The permissions boundary `{prefix}-{environment}-ext-sfn-invoker-boundary` caps the invoker role at
`states:StartExecution`, `states:DescribeExecution` and `states:StopExecution`, whatever its inline
policy says. The inline policy names the registered state machines and never `*`.

## API Gateway

Body logging is off for `/integrations` and `/integrations/{proxy+}`, for every method, because
the requests and responses of those routes carry credentials. Every other setting of the stage
stays as it is for the other routes.

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (20 routes, verified from decorators)

- **GET** (7): `/integrations`, `/integrations/<integration_id>`, `/integrations/<integration_id>/audit`, `/integrations/audit`, `/integrations/sfn-targets`, `/integrations/sfn-targets/<target_id>`, `/integrations/sfn-targets/candidates`
- **POST** (10): `/integrations`, `/integrations/<integration_id>/oauth/authorize`, `/integrations/<integration_id>/resolve`, `/integrations/<integration_id>/reveal`, `/integrations/<integration_id>/rotate`, `/integrations/<integration_id>/test`, `/integrations/oauth/complete`, `/integrations/resolve`, `/integrations/sfn-targets`, `/integrations/sfn-targets/ensure`
- **PATCH** (1): `/integrations/<integration_id>`
- **DELETE** (2): `/integrations/<integration_id>`, `/integrations/sfn-targets/<target_id>`

## Events

Defined in `domain/events.py` (7): `IntegrationCreated`, `IntegrationUpdated`, `IntegrationDeleted`, `CredentialRotated`, `CredentialAccessed`, `HealthStatusChanged`, `RotationReminderDue`.

Confirmed emitted via direct `publish_event(Class(...))` (4): `CredentialRotated`, `IntegrationCreated`, `IntegrationDeleted`, `IntegrationUpdated`.

> Emission also uses indirection (injected_publisher, private_publish_helper, custom_event_publisher), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `integration-authorization-lost`. Corroborate with the domain CDK rule before treating as live.

## Worker directories with handler.py (3)

`rotation_reminder`, `token_refresh`, `token_refresh_scheduler`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (9)

`events`, `integration_name`, `models`, `oauth_providers`, `oauth_signin`, `probes`, `services`, `sfn_slug`, `validation`

## shared_utilities imports (AST)

`(root)`, `config_utils`, `event_constants`, `events`, `health`, `health_route`, `http_client`, `http_exceptions`, `models`, `pagination`, `runtime_registry`, `service_signing`, `service_urls`, `tams`
<!-- generated:facts:end -->
