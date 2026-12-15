---
type: Domain Topic
title: Deprovision resource types
description: The runtime resource types the sweeper deletes, the order it deletes them in, the fields each type requires, and the services that write the registry rows.
status: draft
owners:
- media-platform
sources:
- id: runtime-registry
  title: layers/shared-utilities/python/shared_utilities/runtime_registry.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/runtime_registry.py
- id: resource-sweeper
  title: layers/shared-utilities/python/shared_utilities/resource_sweeper.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/resource_sweeper.py
- id: deprovision-constants
  title: infra/constants/_deploy.py
  resource: ../../../infra/constants/_deploy.py
- id: pipelines-deploy-handler
  title: backend/src/pipelines/workers/deploy_pipeline/handler.py
  resource: ../../../backend/src/pipelines/workers/deploy_pipeline/handler.py
- id: connector-provisioning
  title: backend/src/connectors/api/provisioning_flow.py
  resource: ../../../backend/src/connectors/api/provisioning_flow.py
---

# Deprovision resource types

## Overview

Every runtime resource the sweeper deletes is described by a registry row with a resource type.
The type selects the delete routine, the existence probe, the deletion order and the fields the
row must carry. The registry defines 26 types, and a delete routine and a probe exist for each.
The [overview](overview.md) describes the sweep as a whole.

## Rules and behaviour

- The sweeper sorts each table's rows by ascending rank of their `resource_type`
  (`deletion_order_for`). Registration also writes the rank into the row's `deletion_order`
  attribute, but the sweeper does not read it back, because DynamoDB returns it as a decimal and
  the sweeper accepts only an integer.
- The tables are processed one after another in the order of the configured list. Ordering by
  rank applies within one table.
- A type that is not in the registry takes rank 65: after `rekognition_collection` (64) and
  before `ecs_task_definition` (66), and so before `iam_role` and `iam_policy`. Its delete raises
  an unknown type error, so the row appears in `failed`, and its probe returns `unknown`.
- A delete routine returns `true` when the API accepted the delete and `false` when the API
  reported the resource as absent. The sweeper counts the first as deleted and the second as
  already absent.
- A routine for a type that has no standalone identity raises when a required `extra` field is
  missing. The row appears in `failed` with a message that names the missing field.
- Each row is handled with clients for the row's `region`, and with the sweeper's Region when the
  row has none.
- A row whose `physical_id` is in the protected set is skipped.

### Types

| Resource type | Rank | Physical id | Required `extra` | Behaviour |
|---|---|---|---|---|
| `event_source_mapping` | 10 | Mapping UUID | None | |
| `log_group` | 15 | Log group name | None | |
| `lambda` | 20 | Function name | None | The unqualified name. Deleting `<name>:<n>` would remove only a version. |
| `eventbridge_rule` | 30 | Rule name | None | Targets are removed first. The bus comes from `extra`, then from `arn`, then from a `bus/rule` physical id. |
| `eventsv2_subscriber` | 31 | Subscriber ARN | None | Retried on concurrent modification and throttling. |
| `sqs_queue` | 40 | Queue name | `queue_url` is optional | Without a URL the sweeper looks it up by name. |
| `vector_index` | 45 | Index name | `vector_bucket_name` | An index left in the vector bucket blocks the bucket's stack delete. |
| `state_machine` | 50 | State machine ARN | None | The row's `arn` is used when present. |
| `gateway_target` | 51 | Target id | `gateway_id` | The sweeper role has no `bedrock-agentcore` grant, so the delete is denied. |
| `credential_provider` | 52 | Provider name | `provider_kind`: `api_key` or `oauth2` | The sweeper role has no `bedrock-agentcore` grant, so the delete is denied. |
| `cloudwatch_alarm` | 55 | Alarm name | None | The delete call succeeds for a missing alarm, so the row is reported as deleted. |
| `autoscaling_target` | 56 | Target id | `service_namespace`, `resource_id`, `scalable_dimension` | Scaling policies are deleted, then the target is deregistered. |
| `sagemaker_endpoint` | 57 | Endpoint name | None | The sweeper waits until the endpoint is gone. |
| `sagemaker_endpoint_config` | 58 | Name | None | |
| `sagemaker_model` | 59 | Name | None | |
| `scheduler_schedule` | 61 | Schedule name | None; `group_name` is optional and defaults to `default` | |
| `s3_lifecycle_rule` | 63 | Rule id | `bucket_name` | Removes one rule and keeps the others; deletes the configuration when it was the only rule. |
| `secret` | 63 | Name or ARN | None | Deleted without a recovery window, so the name is free for a redeploy. |
| `rekognition_collection` | 64 | Collection id | None | |
| `s3_inventory_config` | 65 | Configuration id | `bucket_name` | Legacy. Not in the registry, and no producer writes it. Deployments built before the inventory configuration was removed from connectors hold these rows, one per connector bucket. The sweeper deletes them, so the rows do not fail as an unknown type. |
| `ecs_task_definition` | 66 | `family:revision` or ARN | None | Deregisters the revision. An already inactive revision counts as deleted. |
| `bedrock_data_source` | 67 | Data source id | `knowledge_base_id` | Deleted before its knowledge base. |
| `bedrock_knowledge_base` | 68 | Knowledge base id | None | |
| `batch_job_definition` | 69 | `name:revision` or ARN | None | Deregisters the revision. An already inactive revision counts as deleted. |
| `iam_role` | 70 | Role name | None | Clears the permissions boundary, detaches managed policies, deletes inline policies, removes the role from instance profiles, then deletes the role. |
| `iam_policy` | 80 | Policy ARN | `boundary_role_names` and `boundary_user_names`, optional | Detaches the policy from every entity, clears the boundary only where it is this policy, deletes non-default versions, then deletes the policy. |

The SageMaker types, the scaling target and the alarms form a chain: alarms, scaling target,
endpoint, endpoint configuration, then model. The chain precedes the roles because a model names
its execution role.

### Producers

Each producer writes rows into its own service's table. The sweeper scans these tables, and each
table has the producers shown.

| Table | Rows written by |
|---|---|
| `connectors` | Connector provisioning (functions, log groups, event source mappings, rules, subscribers, queues, alarms and the connector role) and the storage-tier lifecycle rules |
| `pipelines` | The pipeline deploy worker (roles, state machines, functions, log groups, task and job definitions, queues, event source mappings, rules, subscribers and schedules) |
| `agents` | The agent tool registry (gateway targets, credential providers and secrets) |
| `integrations` | The external state machine target route (a role) and the integration secrets gateway (secrets) |
| `entities-control` | The face index provisioner (Rekognition collections) |
| `reviews` | The review scheduler (timeout schedules) |
| `schema` | The table is scanned, but no producer in `backend/src` writes registry rows to it |
| `config` | The search index create worker (vector indexes) and the satellite manager (roles and satellite functions, queues and rules) |
| `search-config` | The search provider provisioning worker (knowledge bases and data sources) |
| `webhooks` | The webhook secret store (secrets) |
| `models-runtime` | The model runtime drivers and the model build roles, as platform rows |

### Probes

Verify probes each type with a read call. Most probes report `exists` when the call returns the
resource. These probes differ.

| Type | Probe |
|---|---|
| `ecs_task_definition`, `batch_job_definition` | Only an `ACTIVE` revision exists. A deregistered revision is `absent`. |
| `log_group` | `DescribeSubscriptionFilters` on the exact name, because the sweeper's grant is scoped by name. |
| `cloudwatch_alarm` | `DescribeAlarms`; `exists` when a metric or composite alarm is returned. |
| `s3_lifecycle_rule` | `exists` when the bucket's lifecycle configuration holds a rule with the row's id; a bucket with no lifecycle configuration gives `absent`. |
| `autoscaling_target` | A missing required `extra` field gives `unknown`. |
| `s3_inventory_config` | `GetBucketInventoryConfiguration`. |
| `s3_lifecycle_rule`, `s3_inventory_config` | A bucket that does not exist gives `absent`. |
| `vector_index`, `bedrock_data_source`, `gateway_target`, `s3_lifecycle_rule` and `s3_inventory_config` as above | A missing required `extra` field gives `absent`, for each of these types. |
| `credential_provider` | A `provider_kind` other than `api_key` or `oauth2` gives `absent`. |
| `sqs_queue` | A queue that does not exist gives `unknown`, because the probe does not recognise the SQS not-found code. |

## Interfaces

The rows are written through `RuntimeResourceRegistry.register` and `register_platform`, and
removed through `deregister` and `deregister_platform`. The registry is part of the
[shared utilities layer](../../concepts/shared-utilities.md). The row layout is in the
[overview](overview.md#data-model).

## Errors

| Condition | Result |
|---|---|
| Unknown resource type | The row is reported in `failed`. |
| A required `extra` field is missing | The row is reported in `failed`, with a message that names the field. |
| `credential_provider` with a `provider_kind` other than `api_key` or `oauth2` | The row is reported in `failed`. |
| `iam_policy` whose `arn`, or `physical_id` when `arn` is empty, is not an ARN | The row is reported in `failed`. |
| A SageMaker endpoint still present after the wait | The row is reported in `failed` and names the endpoint. |
| The role lacks the grant for the delete | The row is reported in `failed`. This applies to every `gateway_target` and `credential_provider` row, and verify reports them as `denied`. |
| The API reports the resource as absent | The row is reported in `already_absent`, and the registry row is kept. |
| S3 reports `NoSuchBucket`, `NoSuchConfiguration` or `NoSuchLifecycleConfiguration` | The row is reported in `already_absent`. A connector bucket deleted before teardown takes its rules and configurations with it. |

## Limits

| Limit | Value |
|---|---|
| Wait for a SageMaker endpoint to disappear | 300 seconds, polled every 10 seconds |
| Attempts to delete an EventsV2 subscriber | 8 |

## Related

- [Overview](overview.md)
- [Architecture](architecture.md)
- [Tenancy](../../concepts/tenancy.md)
