---
type: Platform Concept
title: VPC and subnets
description: The VPC, its subnets, route tables, gateways and VPC endpoints, and what runs in each subnet tier.
status: stable
id: concept-network-vpc-and-subnets
---

# VPC and subnets

Source: `infra/stacks/core_stack.py`, `infra/constants/_infrastructure.py` (`VPC`),
`infra/stacks/model_runtime_stack.py`, `infra/constructs/core/vpc_import.py`.

This page describes the VPC that Media Lake creates. For a customer VPC see
[Existing VPC mode](existing-vpc.md).

## Layout

One VPC, `10.0.0.0/16`, across three availability zones. Each zone has three subnets:
public, private and isolated model.

```mermaid
flowchart TB
    internet(["Internet and AWS public endpoints"])

    subgraph vpc["Media Lake VPC 10.0.0.0/16"]
        subgraph private["Private subnets"]
            prv1["AZ 1<br/>10.0.4.0/22"]
            prv2["AZ 2<br/>10.0.8.0/22"]
            prv3["AZ 3<br/>10.0.12.0/22"]
        end
        subgraph public["Public subnets"]
            pub1["AZ 1<br/>10.0.0.0/24<br/>NAT gateway 1"]
            pub2["AZ 2<br/>10.0.1.0/24<br/>NAT gateway 2"]
            pub3["AZ 3<br/>10.0.2.0/24<br/>no NAT gateway"]
        end
        subgraph model["Isolated model subnets"]
            mod1["AZ 1<br/>10.0.16.0/24"]
            mod2["AZ 2<br/>10.0.17.0/24"]
            mod3["AZ 3<br/>10.0.18.0/24"]
        end

        igw["Internet gateway"]
        gwep["Gateway endpoints<br/>S3, DynamoDB"]
        ifep["Interface endpoints, TCP 443<br/>Secrets Manager, EventBridge, EventBridge V2"]
        mods3["Restricted S3 gateway endpoint<br/>3 buckets, 5 actions"]
    end

    prv1 -->|"0.0.0.0/0"| pub1
    prv2 -->|"0.0.0.0/0"| pub2
    prv3 -->|"0.0.0.0/0"| pub1
    public -->|"0.0.0.0/0"| igw
    igw --> internet
    private -.->|"S3, DynamoDB"| gwep
    private -.->|"private DNS"| ifep
    model -.->|"only way out"| mods3
```

Solid arrows are default routes. Dotted arrows are VPC endpoints. An arrow from a box
of subnets applies to every subnet in it.

## Subnets

| Tier | AZ 1 | AZ 2 | AZ 3 | Size | Public IP on launch | Default route |
|---|---|---|---|---|---|---|
| Public | `10.0.0.0/24` | `10.0.1.0/24` | `10.0.2.0/24` | 251 usable each | Yes | Internet gateway |
| Private | `10.0.4.0/22` | `10.0.8.0/22` | `10.0.12.0/22` | 1,019 usable each | No | NAT gateway |
| Model (isolated) | `10.0.16.0/24` | `10.0.17.0/24` | `10.0.18.0/24` | 251 usable each | No | None |

`10.0.3.0/24` and `10.0.19.0` upward are unused.

VPC settings: DNS support on, DNS hostnames on, default tenancy.

## Route tables

Each subnet has its own route table (nine in total).

| Route table | Destination | Target |
|---|---|---|
| Public 1, 2, 3 | `10.0.0.0/16` | local |
| Public 1, 2, 3 | `0.0.0.0/0` | Internet gateway |
| Public 1, 2, 3 | S3 prefix list, DynamoDB prefix list | Gateway endpoints |
| Private 1 | `0.0.0.0/0` | NAT gateway 1 (in Public 1) |
| Private 2 | `0.0.0.0/0` | NAT gateway 2 (in Public 2) |
| Private 3 | `0.0.0.0/0` | NAT gateway 1 (in Public 1) |
| Private 1, 2, 3 | `10.0.0.0/16` | local |
| Private 1, 2, 3 | S3 prefix list, DynamoDB prefix list | Gateway endpoints |
| Model 1, 2, 3 | `10.0.0.0/16` | local |
| Model 1, 2, 3 | S3 prefix list | Restricted S3 gateway endpoint (added by `ModelRuntimeStack`) |

The model route tables have no default route. The general S3 and DynamoDB gateway
endpoints are deliberately not attached to them, so the restricted endpoint is the
only path out of a model subnet.

## Gateways

| Resource | Count | Where | Purpose |
|---|---|---|---|
| Internet gateway | 1 | VPC | Internet path for the public subnets |
| NAT gateway | 2 | Public 1 and Public 2, one Elastic IP each | Outbound internet for the private subnets |

Private subnet 3 uses NAT gateway 1, in another zone.

## VPC endpoints

Three lists: the standard endpoints, the additional endpoints that are off by default,
and the destinations no endpoint can serve.

### Standard endpoints, always created

| Endpoint | Type | Service name | Attached to | Policy | Port |
|---|---|---|---|---|---|
| S3 | Gateway | `com.amazonaws.<region>.s3` | Public and private route tables (6) | Default (full access) | TCP 443 |
| DynamoDB | Gateway | `com.amazonaws.<region>.dynamodb` | Public and private route tables (6) | Default (full access) | TCP 443 |
| Secrets Manager | Interface, private DNS | `com.amazonaws.<region>.secretsmanager` | Private subnets (3 ENIs) | Default | TCP 443 |
| EventBridge | Interface, private DNS | `com.amazonaws.<region>.events` | Private subnets (3 ENIs) | Default | TCP 443 |
| EventBridge V2 | Interface, private DNS | `com.amazonaws.<region>.eventsv2` | Private subnets (3 ENIs) | Default | TCP 443 |
| Model S3 | Gateway | `com.amazonaws.<region>.s3` | Model route tables (3) | Restricted, below | TCP 443 |

The EventBridge V2 endpoint is created only in regions that offer the feature
(`EventsV2.supported`).

Restricted model S3 endpoint policy (`ModelRuntimeStack._create_restricted_s3_endpoint`):

| Allowed buckets | Allowed actions |
|---|---|
| `modelctl-artifacts` bucket, runtime data bucket, derived media bucket | `s3:GetObject`, `s3:ListBucket`, `s3:PutObject`, `s3:AbortMultipartUpload`, `s3:ListMultipartUploadParts` |

### Additional endpoints, off by default

One interface endpoint for every other AWS service that a workload in the private
subnets calls. `CoreStack` creates them only when `network.endpoints` asks for them:
all at once (`endpoints: all`) or one by one, in a Media Lake-created VPC and in an
existing one. With none of them, this traffic leaves through a NAT gateway.

Source: `infra/constants/_infrastructure.py` (`VpcEndpoints`),
`infra/stacks/core_stack.py` (`_create_extra_endpoints`),
`infra/config/models/network_models.py` (`EndpointsConfig`).

| Config name | AWS service | Endpoint suffix | Called from the VPC by | VPC Lambdas permitted |
|---|---|---|---|---|
| `sqs` | SQS | `sqs` | Lambdas that send messages | 51 |
| `kms` | KMS | `kms` | Lambdas that use encrypted data | 36 |
| `sts` | STS | `sts` | `indexes-api`, `models-api` (assume the OpenSearch role); the existing-VPC egress probe | 2 |
| `step_functions` | Step Functions | `states` | Lambdas (start, stop, describe, task callbacks); pipeline containers (task token) | 14 |
| `lambda_api` | Lambda | `lambda` | Lambdas that invoke functions or manage event source mappings | 13 |
| `bedrock` | Bedrock control plane | `bedrock` | `models-api` (model catalog) | 1 |
| `bedrock_runtime` | Bedrock runtime | `bedrock-runtime` | Lambdas that invoke models | 11 |
| `bedrock_agent` | Bedrock knowledge bases | `bedrock-agent` | `search-api`, `derive-bindings` | 2 |
| `bedrock_agent_runtime` | Bedrock retrieval | `bedrock-agent-runtime` | `search-api`, `derive-bindings` | 2 |
| `bedrock_agentcore` | Bedrock AgentCore data plane | `bedrock-agentcore` | `agents-api`, `agents-invocations-indexer` | 2 |
| `bedrock_agentcore_control` | Bedrock AgentCore control plane | `bedrock-agentcore-control` | `agents-api`, `agents-invocations-indexer` | 2 |
| `bedrock_agentcore_gateway` | Bedrock AgentCore gateway | `bedrock-agentcore.gateway` | `agents-api` (lists a target's tools) | 1 |
| `athena` | Athena | `athena` | Cold-tier queries (audit, pipeline archive, console) | 10 |
| `glue` | Glue | `glue` | Cold-tier catalog reads and writes | 10 |
| `s3_tables` | S3 Tables | `s3tables` | Cold-tier tables | 10 |
| `s3_vectors` | S3 Vectors | `s3vectors` | Vector indexes (indexes, entities, console) | 8 |
| `scheduler` | EventBridge Scheduler | `scheduler` | Reviews and collections schedules | 6 |
| `ssm` | SSM Parameter Store | `ssm` | Agents and nodes functions | 5 |
| `location_maps` | Amazon Location maps | `geo.maps` | Entities map routes | 4 |
| `location_places` | Amazon Location places | `geo.places` | Entities place lookups | 4 |
| `rekognition` | Rekognition | `rekognition` | Entities face matching | 4 |
| `cloudwatch_logs` | CloudWatch Logs | `logs` | Pipelines functions (log queries); pipeline containers (`awslogs` driver) | 3 |
| `cloudwatch_metrics` | CloudWatch metrics | `monitoring` | `platform-api`; pipeline containers (node metrics) | 1 |
| `sagemaker_runtime` | SageMaker runtime | `sagemaker.runtime` | `models-api` (invoke runtime models) | 1 |
| `cloudformation` | CloudFormation | `cloudformation` | `platform-api` | 1 |
| `tagging` | Resource Groups Tagging | `tagging` | `platform-api` | 1 |
| `cost_explorer` | Cost Explorer | `ce` | `platform-api` | 1 |
| `ecr_api` | ECR API | `ecr.api` | Pipeline containers (image pull) | 0 |
| `ecr_docker` | ECR Docker registry | `ecr.dkr` | Pipeline containers (image pull) | 0 |
| `ecs` | ECS | `ecs` | Batch GPU instances (the ECS agent on each instance) | 0 |
| `ecs_agent` | ECS agent | `ecs-agent` | Batch GPU instances | 0 |
| `ecs_telemetry` | ECS telemetry | `ecs-telemetry` | Batch GPU instances | 0 |

The service name is `com.amazonaws.<region>.` plus the suffix.

How each one is built:

| Property | Value |
|---|---|
| Type | Interface, private DNS on |
| Subnets | The private subnets whose availability zone offers the service, found at deploy time |
| Security group | One shared `EndpointSg`: inbound TCP 443 from `LambdaSg` and from each private subnet CIDR, outbound closed |
| Endpoint policy | Default (full access) |

Where they are offered, from `ec2 describe-vpc-endpoint-services` in each of the 17
deployable regions:

| Endpoint | Not offered in |
|---|---|
| `bedrock_agent`, `bedrock_agent_runtime` | us-west-1 |
| `bedrock_agentcore`, `bedrock_agentcore_control`, `bedrock_agentcore_gateway` | ap-northeast-3 |
| `location_maps`, `location_places` | us-west-1, eu-west-3, ap-northeast-2, ap-northeast-3 |
| `rekognition` | eu-west-3, eu-north-1, ap-northeast-3 |
| `cost_explorer` | Every region but us-east-1 |
| All others | Offered in all 17 |

An endpoint the region does not offer is left out, and the synth prints a warning.

Some services skip one availability zone of a region. On that date: S3 Vectors in
us-east-1 (`use1-az3`), several Bedrock, S3 Tables and S3 Vectors endpoints in eu-west-2
(`euw2-az4`), two in us-west-2 (`usw2-az4`), and thirteen in ap-northeast-2
(`apne2-az4`), including STS and ECR. Zone names differ per account, so a deploy-time
lookup (`Custom::MediaLakeEndpointSubnets`) gives each endpoint only the private subnets
its service can use. If it can use none, the deploy fails and names the endpoint.

How to read the table:

- **VPC Lambdas permitted** counts the 74 VPC Lambdas whose role allows the service. A
  permission shows what a function may call, not how often.
- **Pipeline containers** are Fargate tasks and Batch GPU jobs. Their needs were read
  from the node middleware (`layers/node-middleware-python`) and the task definitions
  the pipeline provisioner writes. They also use S3, DynamoDB, Secrets Manager and
  EventBridge, which have endpoints already.
- **ECS for Batch GPU instances** is how AWS Batch works, not something read from this
  repository.
- **Amazon Location.** The functions also hold the older `geo:GetMap*` permissions.
  Whether the `geo.maps` endpoint serves that older API was not confirmed.

Things to know before turning them on:

- **Private DNS is VPC-wide.** Each endpoint answers its service's normal hostname for
  everything in the VPC, and `EndpointSg` admits only Media Lake. In a customer VPC
  shared with other workloads, their calls to the same service would be refused.
- **An endpoint the VPC already has.** In an existing VPC, an endpoint with private DNS
  for the same service fails the deploy-time check. Set that name to `false`.
- **Not tested in a deployed stack.** The template, the config and the lookup logic
  are covered by tests, and the lookup logic was run against real
  `describe-vpc-endpoint-services` answers from six regions. No stack was deployed
  with these endpoints on.

### Cannot use a VPC endpoint

| Destination | Called from the VPC by | Why not |
|---|---|---|
| Shared REST API (`execute-api`) | 17 VPC Lambdas have its URL; pipeline containers through `ctx.http` | It is a public regional API. An `execute-api` endpoint serves private APIs only, and with private DNS on it stops calls to public APIs from the VPC |
| Cognito | No VPC workload today | Cognito's endpoint does not serve a user pool that has a domain, and Media Lake's pool has one |
| `checkip.amazonaws.com` | The existing-VPC egress probe | A public internet host, not an AWS service API |
| Third-party HTTPS APIs | Pipeline containers | Outside AWS |
| AWS Marketplace permissions (`aws-marketplace:Subscribe`, `ViewSubscriptions`) | `models-api` | No endpoint with that name is listed. Whether the function makes these calls over the network was not checked |

So internet egress stays required even with every additional endpoint turned on. See
[Internet egress](internet-egress.md).

## What runs where

| Tier | What is placed there | Security group |
|---|---|---|
| Public | The two NAT gateways. No Media Lake compute. | None |
| Private | 74 VPC-attached Lambdas | `LambdaSg` |
| Private | OpenSearch domain (one private subnet per zone it spans; the first private subnet when single-AZ) | `OpenSearchSg` |
| Private | Neptune cluster (subnet group spans all three; writer in the first AZ, readers in the others) | `NeptuneSG` |
| Private | Interface endpoint network interfaces | One security group per endpoint |
| Private | Pipeline node Fargate tasks (no public IP) and Batch GPU instances | `NodeTaskSg` |
| Model | SageMaker async models and model Lambdas, created at runtime | `ModelSg` |
| Outside the VPC | The other 293 Lambdas, API Gateway, CloudFront, Cognito, AgentCore runtimes (network mode `PUBLIC`), 60 CodeBuild projects, Step Functions, SQS, DynamoDB, S3 | Not applicable |

The OpenSearch zone count and the Neptune reader count come from the environment
configuration (`availability_zone_count`, `reader_count`).

### VPC-attached Lambdas by stack

All use the three private subnets and `LambdaSg`.

| Stack | Functions | Reaches |
|---|---|---|
| AgentsServiceStack | `agents-api`, `agents-invocations-indexer` | OpenSearch |
| AssetServiceStack | `indexassetsfn`, `indexsegmentsfn`, `indexsegmententitylinksfn` | OpenSearch |
| AuditServiceStack | `audit-api`, `auditworkerfn`, `auditretryworkerfn`, `auditpurgefn`, `auditdeprovisionfn` | OpenSearch |
| CollectionsServiceStack | `collections-api`, `collections-indexer`, `collections-path-rewrite`, `collections-saved-match`, `collections-purge`, `collections-erasure-sweeper` | OpenSearch |
| CollectionsServiceStack | `collections-relay`, `collections-lifecycle` | No data-store endpoint variable set |
| DataPlaneStack | `provisionerfn` | OpenSearch |
| DataPlaneStack | `graphsyncworker` | Neptune |
| DataPlaneStack | `identityresolutionworker` | OpenSearch, Neptune |
| EntityServiceStack | `entities-api`, `projectionverifierfn` | OpenSearch, Neptune |
| EntityServiceStack | `lineageprojectorfn` | Neptune |
| EntityServiceStack | `indexentitiesfn`, `entityembeddingfn`, `activityrelayfn`, `activityrelaysweeperfn`, `activitypurgefn`, `entitycountdriftfn`, `projectreadplanefn` | OpenSearch |
| EntityServiceStack | `projectschematypesfn`, `derivedepictionsfn` | No data-store endpoint variable set |
| IndexServiceStack | `indexes-api`, `create-search-index`, `delete-search-index`, `assets-reconcile-index`, `assets-index-baseline`, `entities-reconcile-index`, `entities-index-baseline`, `vectors-reconcile-index`, `vectors-index-baseline` | OpenSearch |
| ModelsServiceStack | `models-api`, `modelssearchindexer`, `invocationsindexer` | OpenSearch |
| NodesServiceStack | `nodes-api`, `nodes-catalog-seeder`, `nodes-preset-search-indexer` | OpenSearch |
| PipelinesServiceStack | `pipelines-api`, `pipelinesearchindexerfn`, `pipeline-execution-stream-dispatcher`, `pipeline-execution-archiver`, `pipeline-playback-event-writer`, `pipeline-playback-journal-replay`, `pipeline-playback-state-rebuild`, `pipeline-playback-coverage` | OpenSearch |
| PlatformConsoleServiceStack | `platform-api` | OpenSearch, Neptune |
| ReviewServiceStack | `reviews-api`, `reviews-indexer` | OpenSearch |
| ReviewServiceStack | `reviews-events`, `reviews-scheduled` | No data-store endpoint variable set |
| SearchServiceStack | `search-api`, `derive-bindings`, `register-saved-match`, `reregister-saved-matches`, `evaluate-saved-matches`, `backfill-saved-match`, `erase-saved-matches` | OpenSearch |
| TemplatesServiceStack | `templates-api`, `templates-publisher`, `templates-os-projector`, `templates-import-task`, `templates-rollback-task`, `templates-lineage-events` | OpenSearch |

"Reaches" is read from each function's `OPENSEARCH_*` and `NEPTUNE_*` endpoint
environment variables in the synthesized template. Function names carry the
`<prefix>-<env>-` prefix in a deployment.

## Other network settings

| Setting | Value |
|---|---|
| VPC flow log | All traffic (accepted and rejected), to a KMS-encrypted CloudWatch log group, 30-day default retention |
| Default security group | All rules removed (`Custom::VpcRestrictDefaultSG`) |
| Network ACLs | None created. The VPC's default ACL (allow all) applies; security groups do the filtering |
| DNS | Amazon-provided resolver. Interface endpoints use private DNS, so the normal service hostnames resolve to private addresses |
| IPv6 | Not configured in the VPC |

## Published network parameters

`CoreStack` publishes the network to SSM. Other stacks read these instead of using
cross-stack references. Lists are comma-separated and index-aligned.

| Parameter | Value |
|---|---|
| `/<prefix>/<env>/core/vpc-id` | VPC id |
| `/<prefix>/<env>/core/private-subnet-ids` | Private subnet ids |
| `/<prefix>/<env>/core/private-subnet-azs` | Their availability zones, same order |
| `/<prefix>/<env>/core/lambda-sg-id` | `LambdaSg` id |
| `/<prefix>/<env>/core/opensearch-sg-id` | `OpenSearchSg` id |
| `/<prefix>/<env>/core/model-subnet-ids` | Model subnet ids |
| `/<prefix>/<env>/core/model-subnet-azs` | Their availability zones, same order |
| `/<prefix>/<env>/core/model-route-table-ids` | Their route tables, same order |
| `/<prefix>/<env>/core/model-sg-id` | `ModelSg` id |
| `/<prefix>/<env>/core/network/mode` | `existing`, written only in existing-VPC mode |
| `/<prefix>/<env>/core/network/model-subnets` | `created`, `existing` or `shared` (`models_use_private_subnets`: the model lists name the private subnets), written only in existing-VPC mode |
