---
type: Domain Overview
id: domain-deprovision
title: Deprovision
description: The Deprovision service deletes the AWS resources that Media Lake services create at runtime outside CloudFormation, when a deployment is deleted or an operator invokes it.
status: draft
owners:
- media-platform
resource_refs:
- construct:DeprovisionService
sources:
- id: backend-src-deprovision
  title: backend/src/deprovision/sweeper/handler.py
  resource: ../../../backend/src/deprovision/sweeper/handler.py
- id: deprovision-construct
  title: infra/constructs/domain/deprovision.py
  resource: ../../../infra/constructs/domain/deprovision.py
- id: deprovision-stack
  title: infra/stacks/deprovision_stack.py
  resource: ../../../infra/stacks/deprovision_stack.py
- id: deprovision-constants
  title: infra/constants/_deploy.py
  resource: ../../../infra/constants/_deploy.py
- id: resource-sweeper
  title: layers/shared-utilities/python/shared_utilities/resource_sweeper.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/resource_sweeper.py
- id: runtime-registry
  title: layers/shared-utilities/python/shared_utilities/runtime_registry.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/runtime_registry.py
- id: table-coverage-test
  title: infra/tests/stacks/test_deprovision_table_coverage.py
  resource: ../../../infra/tests/stacks/test_deprovision_table_coverage.py
- id: provider-failure-test
  title: infra/tests/custom_resources/test_provider_handlers_raise_on_failure.py
  resource: ../../../infra/tests/custom_resources/test_provider_handlers_raise_on_failure.py
- id: pipelines-deploy-handler
  title: backend/src/pipelines/workers/deploy_pipeline/handler.py
  resource: ../../../backend/src/pipelines/workers/deploy_pipeline/handler.py
---

# Deprovision

## Purpose

Media Lake services create AWS resources at runtime, after CloudFormation has finished, that
CloudFormation does not manage: per-pipeline IAM roles, Lambda functions and state machines,
queues, rules, schedules, model endpoints, knowledge bases and similar. When a deployment is
deleted, those resources would remain and would block the deletion of the stacks that own the
things they reference. The Deprovision service records nothing itself. It reads the records that
other services write for each runtime resource, deletes the resources in dependency order, and
reports what it deleted, what was already absent and what failed.

## Responsibilities

The service owns:

- the sweeper Lambda function that deletes recorded runtime resources;
- the read-only verification action that reports whether each recorded resource still exists;
- the CloudFormation custom resource that runs the sweeper when the Deprovision stack is deleted;
- the sweeper's IAM role and the list of service tables it scans;
- the SSM parameter that publishes the sweeper's ARN for on-demand invocation.

It does not own:

| Concern | Owner |
|---|---|
| Writing and removing registry rows when a resource is created or deleted | The service that creates the resource, through the shared registry in `shared_utilities.runtime_registry` |
| Deleting a tenant's data and resources when a tenant is erased | [Tenants](../tenants/overview.md) and the services that hold tenant data; the sweeper is not part of that path |
| Deleting resources that CloudFormation manages | CloudFormation |
| Creating and deleting a pipeline's resources during normal operation | [Pipelines](../pipelines/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Runtime resource | An AWS resource that application code creates after deployment and that no CloudFormation template declares. |
| Registry row | One item in a service's own DynamoDB table that describes a runtime resource: its type, physical identifier, ARN, Region and type-specific `extra` fields. |
| Registry | The `RuntimeResourceRegistry` class in `shared_utilities`, which services call to write and remove registry rows. |
| Sweep | One run that scans the configured tables, deletes each recorded resource and reports the outcome. |
| Verify | A read-only run that probes each recorded resource and reports a verdict without deleting anything. |
| Deletion order | The rank of a resource type. Rows are deleted in ascending rank, so dependents go before the resources they depend on. |
| Protected identifier | A physical identifier the sweeper never deletes: the sweeper's own function and the custom resource provider's function. |
| Already absent | A resource whose delete call reported that it does not exist. The sweeper counts it apart from a deletion. |
| Verdict | The result of a verify probe: `exists`, `absent`, `denied` or `unknown`. |
| Platform row | A registry row stored under the reserved `PLATFORM` tenant, for a deployment-wide resource that no tenant owns. |

## Architecture

```mermaid
flowchart LR
    cfn[CloudFormation stack delete] --> cr[Custom resource]
    cr --> provider[Provider function]
    provider -- invoke, sweep --> sweeper[Sweeper function]
    operator[Operator] -- invoke, sweep or verify --> sweeper
    sweeper -- scan registry rows --> tables[(Service tables)]
    sweeper -- delete or probe --> aws[AWS resources]
    sweeper -- clear or mark rows --> tables
```

The diagram shows the two ways the sweeper is invoked, the service tables it scans, and the AWS
resources it deletes or probes.

The Deprovision stack depends on every other stack, so CloudFormation deletes it first and the
sweeper runs while the service tables and the resources they describe still exist. The custom
resource acts only on Delete. See [architecture](architecture.md).

## Data model

The service stores no records of its own. It reads and updates registry rows that other services
write into their own tables. Every row is in the table of the service that created the resource,
under the partition key `TENANT#<tenant>` and the sort key
`RESOURCE#<service>#<resource_type>#<physical_id>`.

```mermaid
erDiagram
    SERVICE_TABLE ||--o{ REGISTRY_ROW : holds
    REGISTRY_ROW {
        string partition_key PK "TENANT#tenant_id"
        string SK "RESOURCE#service#resource_type#physical_id"
        string entity_type "RUNTIME_RESOURCE"
        string tenant_id
        string service
        string resource_type
        string physical_id
        string arn
        string region
        string account_id
        number deletion_order
        string created_at
        string parent_entity_id
        map extra
        string sweep_status "absent_unverified, after a sweep"
        string sweep_checked_at
    }
```

The diagram shows the shape of one registry row and that each row lives in a service table.

| Attribute | Meaning |
|---|---|
| `entity_type` | Always `RUNTIME_RESOURCE`. |
| `tenant_id` | The tenant that owns the resource, or `PLATFORM` for a deployment-wide resource. |
| `service` | The service that registered the row. It is part of the sort key and of each verify result entry. |
| `resource_type` | One of the types in [resource types](resource-types.md). |
| `physical_id` | The identifier the delete API takes: a name, a UUID or an ARN, depending on the type. |
| `arn`, `region`, `account_id` | Optional. The sweeper uses `region` to build the client for the row, and `arn` where the API needs one. |
| `permissions_boundary_arn`, `parent_entity_id`, `created_by` | Optional descriptive fields written by the producer. |
| `created_at` | The registration time as a UTC ISO timestamp. |
| `deletion_order` | The rank of the type, written at registration. The sweeper does not read it back, because DynamoDB returns numbers as decimals and the sweeper accepts only an integer. It orders rows by the rank of their `resource_type`. |
| `extra` | Type-specific fields that identify resources with no standalone identity. |
| `sweep_status`, `sweep_checked_at` | Written by the sweeper on a row whose resource was absent. `sweep_status` is `absent_unverified`. |

Deletion rules for the rows:

- A confirmed deletion removes the row.
- A resource the API reports as absent keeps its row, stamped `absent_unverified`, because an
  absent result for a resource that was recorded as created most often means the recorded
  identifier is wrong and the real resource is still live.
- A failed deletion leaves the row unchanged.
- A sweep started with `clear_registry` set to `false` neither removes nor stamps any row.

Rows that name deployment-wide resources are stored under `TENANT#PLATFORM`. The sentinel is the
reserved tenant defined in `shared_utilities.reserved_tenants`.

### Resource types and producers

The registry defines 26 resource types, each with a delete routine and an existence probe, and 11
tables are scanned. The types, their deletion order, the `extra` fields they require and the
service that writes each kind of row are in [resource types](resource-types.md).

## Interfaces

The service has no HTTP routes and publishes and consumes no events, so it has no `api.md` or
`events.md`. Its interfaces are the sweeper's invocation payloads, the custom resource and one SSM
parameter.

### Sweeper payloads

The sweeper function is `{prefix}-{env}-deprovision-sweeper`, with handler `handler.handler`.
It reads the `action` key of the event, case-insensitively.

| Payload | Behaviour |
|---|---|
| `{"action": "verify"}` | Probes every recorded resource and deletes nothing. Safe against a live deployment. |
| `{"action": "sweep", "clear_registry": false}` | Sweeps, and leaves every registry row in place as evidence. |
| `{"action": "sweep", "trigger": "cfn_delete"}` | The payload the custom resource provider sends. A full sweep that clears rows. |
| Any other payload, including an empty one | A full sweep that clears rows. |

Only the boolean `false` for `clear_registry` leaves rows in place. A missing key, `null`, `0`,
`"false"` and any other value clear the rows.

### Sweep result

A sweep returns a dictionary.

| Key | Meaning |
|---|---|
| `status` | `success`, or `partial_failure` when `failed_count` is above zero. |
| `deleted_count`, `deleted` | Resources whose delete call the API accepted, each as `resource_type` and `physical_id`. |
| `already_absent_count`, `already_absent` | Resources the API reported as not existing. |
| `failed_count`, `failed` | Resources that could not be deleted, each with an `error` string. An access denial is a failure. |
| `scanned_tables` | Tables that were scanned. |
| `missing_tables` | Configured tables that do not exist. They are skipped and do not change `status`, so the stack delete proceeds and any rows that belong to such a table are never swept. |

When no table names are configured, the sweep returns `success` with every count at zero and logs
a warning.

### Verify result

| Key | Meaning |
|---|---|
| `status` | `ok`, or `attention` when any resource has the verdict `denied` or `unknown`, or any configured table is missing. A resource with the verdict `absent` does not change the status. |
| `counts` | The number of rows per verdict. |
| `exists`, `absent`, `denied`, `unknown` | The rows behind each verdict, each as `resource_type`, `physical_id` and `service`. |
| `scanned_tables`, `missing_tables` | As for a sweep. |

The verdicts mean the following.

| Verdict | Meaning |
|---|---|
| `exists` | The resource is present and the sweeper can see it. |
| `absent` | The API reports no such resource, or the probe finds no active revision or matching rule. For something just created, the recorded identifier is wrong. |
| `denied` | The probe was refused, which predicts that the delete would be refused. |
| `unknown` | No probe exists for the type, an `autoscaling_target` row lacks a required `extra` field, or an unexpected error occurred. A `sqs_queue` row whose queue does not exist also gets `unknown`, because the probe does not recognise the SQS not-found code. A row of another type that lacks its required `extra` field gets `absent`. |

### Custom resource

The custom resource `DeprovisionResource` has the properties `Environment`, `ResourcePrefix` and
`ServiceTables`. Create and Update requests return the physical resource identifier
`deprovision-<environment>` and invoke nothing. A Delete request invokes the sweeper
synchronously. See [Failure handling](#failure-handling).

### SSM parameter and output

The parameter `/{prefix}/{env}/deprovision/sweeper-lambda-arn` holds the sweeper function's ARN.
The stack output `SweeperLambdaArn` holds the same value.

### Permissions

The service has no route permissions. The sweeper's own IAM grants are listed in
[Security and tenancy](#security-and-tenancy).

## Configuration

The service has no block in the deployment configuration file. Its settings are constants in
`infra/constants/_deploy.py` and properties of the construct.

| Setting | Value | Source |
|---|---|---|
| Sweep timeout | 14 minutes | `Deprovision.SWEEP_TIMEOUT_MINUTES` |
| Sweeper memory | 1,024 MB | `Deprovision.SWEEP_MEMORY_MB` |
| Sweeper runtime | Python 3.13, `arm64` | The construct |
| Sweeper layers | The `shared-utilities` layer and the AWS-managed Powertools layer | The construct |
| Provider timeout | 15 minutes (the sweep timeout plus one minute) | The construct |
| Provider memory | 256 MB | The construct |
| Provider client read timeout | 870 seconds (the sweep timeout in seconds plus 30) | `SWEEP_READ_TIMEOUT_SECONDS` |
| Log retention | The deployment's Lambda log retention; 30 days when the construct receives none | The stack properties |
| Removal policy | `DESTROY` for the stack's own resources | The stack properties |

Environment variables of the sweeper function:

| Variable | Meaning |
|---|---|
| `SERVICE_TABLE_NAMES` | The comma-separated physical names of the tables to scan. |
| `PROTECTED_PHYSICAL_IDS` | The comma-separated identifiers the sweeper never deletes: its own function name and the provider's function name. |
| `POWERTOOLS_SERVICE_NAME` | `deprovision-sweeper`. |
| `POWERTOOLS_LOG_LEVEL` | `INFO`. |

The swept tables are listed in `Deprovision.SERVICE_TABLE_NAMES` and resolved to
`{prefix}-{env}-<name>`. The list holds `connectors`, `pipelines`, `agents`, `integrations`,
`entities-control`, `reviews`, `schema`, `config`, `search-config`, `webhooks` and
`models-runtime`. A service whose table is missing from the list is not swept, because the
sweeper scans only listed tables and its DynamoDB grant is built from the same list.

## Dependencies

| Calls | For |
|---|---|
| DynamoDB | Scanning the service tables, deleting registry rows and stamping absent rows. |
| Lambda, EventBridge, EventBridge Scheduler, Step Functions, SQS, CloudWatch, CloudWatch Logs | Deleting and probing the resources of those services. |
| ECS, AWS Batch | Deregistering task and job definitions. |
| SageMaker, Application Auto Scaling | Deleting model endpoints, configurations, models and scaling targets. |
| Secrets Manager, Rekognition, Bedrock, S3, S3 Vectors | Deleting secrets, collections, knowledge bases and data sources, bucket configurations and vector indexes. |
| Bedrock AgentCore | Deleting gateway targets and credential providers. The sweeper role holds no `bedrock-agentcore` grant, so these deletes are denied. See [resource types](resource-types.md#errors). |
| IAM | Deleting runtime roles and customer-managed policies. |
| KMS | Decrypting the customer-managed key that encrypts two of the swept tables. |
| SSM Parameter Store | Resolving the core key ARN at deploy time. |

| Called by | For |
|---|---|
| CloudFormation, through the custom resource provider | The sweep on stack delete. |
| Operators | On-demand sweep and verify, using the ARN in the SSM parameter. |

Every service that registers rows depends on the registry contract: registration is mandatory for
each runtime resource type, and the physical name must start with `{prefix}-{env}-` so that the
sweeper's IAM name glob covers it. See the [shared utilities layer](../../concepts/shared-utilities.md).

## Security and tenancy

- The sweep is deployment-wide. It scans every tenant's registry rows in each table and acts on
  all of them. The custom resource provider and operators are its only callers.
- Rows for deployment-wide resources are stored under the reserved `PLATFORM` tenant, which no
  tenant-scoped key can address. See [tenancy](../../concepts/tenancy.md).
- The sweeper never deletes an identifier in `PROTECTED_PHYSICAL_IDS`. It logs the skip, counts
  the row in no total and leaves the row.
- The sweeper's role grants deletion only. Most grants are scoped to the `{prefix}-{env}-*` name
  glob. The table below lists the grants and their scope.

| Statement | Scope |
|---|---|
| `ReadDeleteServiceTables` | The listed tables and their indexes in the stack's Region: `Scan`, `Query`, `GetItem`, `DeleteItem`, `BatchWriteItem` and `UpdateItem`. |
| `UseCoreKeyThroughDynamoDb` | The core KMS key (from `/{prefix}/{env}/core/kms-key-arn`): `Decrypt`, `DescribeKey` and `GenerateDataKey`, only through DynamoDB in the stack's Region. |
| `DeleteRuntimeLambdas` | Functions named `{prefix}-{env}-*` in any Region, and event source mappings. |
| `DeleteRuntimeStateMachines` | State machines named `{prefix}-{env}-*` in the stack's Region. |
| `DeregisterRuntimeTaskDefinitions` | `ecs:DeregisterTaskDefinition` on `*`. The action has no resource-level permission. |
| `DescribeRuntimeTaskDefinitions` | `ecs:DescribeTaskDefinition` on `*`, for the probe. |
| `DeregisterRuntimeJobDefinitions` | Batch job definitions named `{prefix}-{env}-*`. |
| `DescribeRuntimeJobDefinitions` | `batch:DescribeJobDefinitions` on `*`, for the probe. |
| `DeleteRuntimeQueues` | Queues named `{prefix}-{env}-*` in any Region. |
| `DeleteRuntimeRules` | Rules named `{prefix}-{env}-*` on the default bus or any bus, in any Region. |
| `DeleteRuntimeSubscribers` | EventsV2 subscribers named `{prefix}-{env}-*` in the stack's Region. |
| `DeleteRuntimeSchedules` | Schedules named `{prefix}-{env}-*` in any schedule group of the stack's Region. |
| `DeleteRuntimeAlarms` | `cloudwatch:DeleteAlarms` and `DescribeAlarms` on `*`. |
| `DeleteRuntimeModelEndpoints` | SageMaker endpoints, endpoint configurations and models named `{prefix}-{env}-model-*`, lower-cased. |
| `DeregisterRuntimeModelScaling`, `DescribeRuntimeModelScaling` | Scalable targets in the stack's account and Region; the describe actions on `*`. |
| `DeleteRuntimeModelAlarms` | Alarms named `{prefix}-{env}-model-*`. |
| `DeleteRuntimeLogGroups` | Log groups under `/aws/lambda/{prefix}-{env}-*` and `/aws/vendedlogs/states/{prefix}-{env}-*` in any Region, and groups named `{prefix}-{env}-model-*` in the stack's Region. |
| `DeleteRuntimeInventoryConfigs` | `s3:PutInventoryConfiguration` and `s3:GetInventoryConfiguration` on `*`, because the bucket is the connector's source bucket. |
| `DeleteRuntimeLifecycleRules` | `s3:GetLifecycleConfiguration` and `s3:PutLifecycleConfiguration` on `*`. |
| `DeleteRuntimeVectorIndexes` | S3 Vectors buckets named `{prefix}-{env}-*` and their indexes. |
| `DeleteRuntimeSecrets` | Secrets named `{prefix}-{env}-*` and secrets under the path `{prefix}-{env}/`. |
| `DeleteRuntimeFaceCollections` | Rekognition collections named `{prefix}-{env}-*`. |
| `DeleteRuntimeKnowledgeBases` | Bedrock knowledge bases and data sources, only where the resource tag `medialake:deployment` equals `{prefix}-{env}`. |
| `DeleteRuntimeRoles` | Roles named `{prefix}-{env}-*`. |
| `DeleteRuntimePolicies` | Customer-managed policies named `{prefix}-{env}-*`. |
| `DetachRuntimePoliciesFromEntities` | Detach and boundary-clear actions on any user or group. |

For a source bucket in another account, the inventory and lifecycle grants are necessary but not
sufficient. The bucket's own policy must also allow the sweeper role, and those configurations are
otherwise removed by the connector's own delete path.

## Limits

| Limit | Value | Source |
|---|---|---|
| Sweep timeout | 14 minutes | `SWEEP_TIMEOUT_MINUTES` |
| Wait for a SageMaker endpoint to disappear after deletion | 300 seconds, polled every 10 seconds | `ENDPOINT_DELETE_WAIT_SECONDS`, `ENDPOINT_DELETE_POLL_SECONDS` |
| Attempts to delete an EventsV2 subscriber | 8, with a pause of at most 8 seconds that doubles from 0.5 seconds | `_delete_eventsv2_subscriber` |
| Provider invocation attempts | 1, with no client retry | The provider code |
| Error text carried into a stack failure | The first 512 characters | The provider code |
| Sweep result text carried into the custom resource data | The first 1,024 characters | The provider code |

The sweeper deletes one resource at a time. A sweep that exceeds the function timeout fails, and
the next sweep resumes from the rows that remain.

## Operations

### Failure handling

A failed sweep fails the stack delete. On a Delete request the provider raises when the sweeper
invocation raises, when the response carries a `FunctionError`, or when `status` is anything other
than `success`, which includes `partial_failure`. CloudFormation then leaves the Deprovision stack
in `DELETE_FAILED` and shows the first 512 characters of the sweep result. After the cause is
fixed, the delete is retried; the sweep is idempotent and works on the rows that remain.

The provider makes one invocation attempt, so a retry never starts a second sweep beside a
running one. Its client read timeout exceeds the sweeper's own timeout, so a long sweep is not cut
off.

### Verification before teardown

Running verify against a live deployment shows, per recorded resource, whether it exists, whether
the sweeper is permitted to see it and whether any configured table is missing. A `denied` verdict
predicts an access failure during the sweep. An `absent` verdict for a resource that was just
created shows a wrong recorded identifier. `attention` status means a `denied` or `unknown`
verdict or a missing table. A `denied` verdict is expected for `gateway_target` and
`credential_provider` rows.

### Sweep order

Rows are deleted in ascending rank of their resource type. Ordering applies within one table's
rows. The tables are processed one after another in the order of the configured list, so a
dependency between rows in different tables is ordered by the table list, not by rank.

### Observability

The sweeper logs a start line, an information line for each protected resource, a warning for
each absent resource, an error for each failed resource and a summary of counts. The log group is
`/aws/lambda/{prefix}-{env}-deprovision-sweeper`. The provider's log group is
`/aws/lambda/{prefix}-{env}-deprovision-provider`. The service defines no alarm and no dashboard.

## Related

- [Architecture](architecture.md)
- [Resource types](resource-types.md)
- [Pipelines](../pipelines/overview.md)
- [Connectors](../connectors/overview.md)
- [Models](../models/overview.md)
- [Tenancy](../../concepts/tenancy.md)
- [Shared utilities](../../concepts/shared-utilities.md)
- [Satellite regions](../../concepts/satellite-regions.md)
- [Infrastructure architecture](../../concepts/infrastructure-architecture.md)
