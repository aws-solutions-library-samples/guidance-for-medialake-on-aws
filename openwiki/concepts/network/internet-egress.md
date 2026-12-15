---
type: Platform Concept
title: Internet egress
description: What still needs internet access from the VPC when every VPC endpoint is turned on, and what removing that need would take.
status: stable
id: concept-network-internet-egress
---

# Internet egress: what still needs it

Question this page answers: with every VPC endpoint turned on, what in the VPC still
needs a path to the internet, apart from pipeline executions?

"Internet" here means traffic that leaves the private subnets through a NAT gateway,
or through the customer's egress route in [existing VPC mode](existing-vpc.md).
Compute outside the VPC never uses that path, so it is out of scope.

## Short answer

Internet egress is still required. The standard VPC endpoints are five services: S3,
DynamoDB, Secrets Manager, EventBridge and EventBridge V2. Everything else the VPC
Lambdas call is an AWS API with no endpoint in this VPC by default, or the platform's
own public REST API.

The [additional endpoints](vpc-and-subnets.md#additional-endpoints-off-by-default)
(`network.endpoints: all`, off by default) move the AWS API calls below off the NAT
gateways. They do not remove the need for egress: the shared REST API, the existing-VPC
egress probe and third-party APIs still use it.

- 72 of the 74 VPC Lambdas are permitted to call at least one such destination.
- All of it is TCP 443 to AWS-owned hostnames. No VPC Lambda calls a third-party host.
- In existing VPC mode the deploy itself fails without internet egress.

```mermaid
flowchart LR
    subgraph private["Private subnets"]
        vlam["74 VPC Lambdas"]
        nodes["Pipeline executions<br/>Fargate tasks, Batch GPU"]
        probe["Egress probe<br/>existing VPC deploy only"]
        stores["OpenSearch, Neptune"]
    end

    subgraph inside["Stays inside the VPC"]
        ep["S3, DynamoDB, Secrets Manager,<br/>EventBridge, EventBridge V2 endpoints"]
    end

    subgraph out["Needs internet egress, TCP 443"]
        awsapi(["AWS APIs with no endpoint<br/>SQS, KMS, Step Functions, Bedrock,<br/>Lambda, STS, SSM and others"])
        restapi(["Shared REST API<br/>regional public endpoint"])
        acgw(["AgentCore gateway"])
        checkip(["checkip.amazonaws.com"])
        third(["Third-party HTTPS APIs"])
        ecr(["ECR, CloudWatch Logs"])
    end

    vlam --> ep
    nodes --> ep
    vlam --> stores
    vlam --> awsapi
    vlam --> restapi
    vlam --> acgw
    probe --> awsapi
    probe --> checkip
    nodes --> awsapi
    nodes --> ecr
    nodes --> third
```

Third-party hosts and ECR image pulls belong to pipeline executions only.

## What the five endpoints cover

| Destination | Path with all endpoints on |
|---|---|
| S3 | Gateway endpoint |
| DynamoDB | Gateway endpoint |
| Secrets Manager | Interface endpoint |
| EventBridge (`PutEvents`) | Interface endpoint |
| EventBridge V2 | Interface endpoint, where the region offers it |
| OpenSearch (443), Neptune (8182) | Local route. Never left the VPC |

## What still leaves the VPC, outside pipeline executions

Counted from the IAM permissions of the 74 VPC Lambdas in the synthesized templates.
A permission is a ceiling: it shows what a function may call, not how often.

| Destination | VPC Lambdas permitted | Examples | Hostname |
|---|---|---|---|
| SQS (send) | 51 | Indexers, API handlers, workers | `sqs.<region>.amazonaws.com` |
| Shared REST API, signed service-to-service calls | 38 permitted; 17 have the base URL configured | `entities-api`, `search-api`, `pipelines-api`, `templates-api`, `collections-api`, the reconcile and baseline workers | `<api-id>.execute-api.<region>.amazonaws.com` |
| KMS | 36 | Most functions that touch encrypted data | `kms.<region>.amazonaws.com` |
| Step Functions | 14 | `pipelines-api`, `templates-*`, `reviews-*`, `models-api` | `states.<region>.amazonaws.com` |
| Bedrock | 13 (11 may invoke models) | `entities-api`, `entityembeddingfn`, `search-api`, `models-api` | `bedrock-runtime.<region>.amazonaws.com`, `bedrock.<region>.amazonaws.com` |
| Lambda API | 13 | `agents-api`, `pipelines-api`, `search-api`, `platform-api` | `lambda.<region>.amazonaws.com` |
| Athena, Glue, S3 Tables (cold tier) | 10 | `audit-*`, `pipeline-execution-archiver`, `pipelines-api`, `platform-api` | `athena.`, `glue.`, `s3tables.<region>.amazonaws.com` |
| S3 Vectors | 8 | `indexes-api`, `create-search-index`, `entities-api` | `s3vectors.<region>.amazonaws.com` |
| SSM Parameter Store | 5 | `agents-api`, `nodes-api`, `nodes-catalog-seeder` | `ssm.<region>.amazonaws.com` |
| EventBridge Scheduler | 6 | `reviews-api`, `reviews-events`, `reviews-scheduled`, `collections-api`, `collections-purge` | `scheduler.<region>.amazonaws.com` |
| Amazon Location (maps, places) | 4 | `entities-api` | `maps.geo.`, `places.geo.<region>.amazonaws.com` |
| Rekognition | 4 | `entities-api` | `rekognition.<region>.amazonaws.com` |
| STS (`AssumeRole` for the OpenSearch role) | 2 | `indexes-api`, `models-api` | `sts.<region>.amazonaws.com` |
| Bedrock AgentCore control plane and gateway | 2 | `agents-api`, `agents-invocations-indexer` | `bedrock-agentcore*.<region>.amazonaws.com`, the gateway URL |
| SageMaker runtime | 1 | `models-api` | `runtime.sagemaker.<region>.amazonaws.com` |
| AWS Marketplace | 1 | `models-api` | Marketplace API endpoint |
| CloudWatch Logs queries | 3 | `pipelines-api`, `pipelinesearchindexerfn`, `pipeline-execution-stream-dispatcher` | `logs.<region>.amazonaws.com` |
| CloudWatch metrics, CloudFormation, Cost Explorer, resource tagging | 1 | `platform-api` (the operations console) | `monitoring.`, `cloudformation.`, `tagging.<region>.amazonaws.com`; Cost Explorer's global endpoint |

Notes on reading the table:

- **SQS.** Receiving from a queue is done by the Lambda service for an event source
  mapping, not from the function's network interface. Only sends count, so the row
  counts `SendMessage`.
- **KMS.** Much KMS use happens inside S3, SQS and DynamoDB on the caller's behalf and
  needs no network path from the function. The permission still allows direct calls.
- **Two functions need none of this:** `pipeline-playback-state-rebuild` and
  `provisionerfn`. Their permissions cover only DynamoDB, EventBridge, S3 and
  OpenSearch.
- **Logs and traces.** A Lambda's own log lines and X-Ray traces are delivered by the
  Lambda service, not through the VPC. This is AWS behaviour, not something this
  repository configures.

Things in the private subnets that need no internet at all: OpenSearch, Neptune and
the interface endpoints. They never start a connection.

The model subnets need no internet and must have none.

## Deploy time, existing VPC mode

`CoreStack` runs an egress probe in every private subnet
(`infra/custom_resources/network_lookup/probe.py`). It must complete a TLS handshake on
TCP 443 with both hosts, or the deploy fails:

| Host | Reachable through a VPC endpoint? |
|---|---|
| `sts.<region>.amazonaws.com` | Only if the customer VPC has an STS interface endpoint with private DNS |
| `checkip.amazonaws.com` | No. It is a public internet host |

So an existing-VPC deployment cannot be made fully private today, whatever endpoints
are present. The route check before the probe also fails a private subnet that has no
route for public IPv4 addresses.

## Pipeline executions, for comparison

Fargate tasks and Batch GPU instances need what the Lambdas need, plus:

| Destination | Why |
|---|---|
| ECR (`api.ecr`, `dkr.ecr`) | Pull the node image |
| CloudWatch Logs | The task's log driver writes from the task's network interface |
| Step Functions | The container reports success or failure with the task token |
| Third-party HTTPS APIs | Whatever the pipeline's nodes call |

Pipeline node Lambdas are not in the VPC and use no VPC egress.

## What removing the internet need would take

Item 1 is built, as an option. Items 2, 4 and 5 are not. This is a starting list, not a
design.

1. Interface endpoints for each AWS service in the table above. Built: turn them on
   with `network.endpoints` (off by default). The list is in
   [VPC and subnets](vpc-and-subnets.md#additional-endpoints-off-by-default). The
   minimum set for the Lambdas is `sqs`, `kms`, `sts`, `step_functions`,
   `bedrock_runtime`, `lambda_api` and `ssm`.
2. A private path to the shared REST API. It is a regional public API today. An
   `execute-api` interface endpoint serves private APIs only. The API Gateway guide
   says that with private DNS turned on, the default endpoint of public APIs cannot be
   reached from the VPC. So this needs a design change, not only an endpoint.
3. A check, per region, that each of those endpoints is offered there. It was made with
   `ec2 describe-vpc-endpoint-services` in the 17 deployable regions; the result is
   in `VpcEndpoints.NOT_OFFERED` and `ONLY_IN`. Two things were not
   confirmed: whether the `geo.maps` endpoint serves the older Amazon Location maps API
   (`geo:GetMap*`), and the Marketplace permissions, which have no endpoint and may not
   be network calls from the function at all. Cognito's endpoint does not serve a user
   pool that has a domain, and Media Lake's pool has one. Only Lambdas outside the VPC
   call Cognito today.
4. A change to the egress probe, which requires a public internet host.
5. For pipeline executions: the `ecr_api`, `ecr_docker`, `cloudwatch_logs` and ECS
   endpoints exist as options. Third-party APIs cannot be served by any endpoint.

Risk: turning off egress before items 1 to 4 exist breaks most API routes and the
deploy.

## How this was checked

- The role of each of the 74 VPC Lambdas is resolved in the synthesized templates,
  including shared roles published through SSM, and its allowed actions are grouped
  by service.
- Outbound HTTP calls in the backend packages behind those functions are read. Each
  one targets the shared REST API or the AgentCore gateway.
- Endpoint availability per region comes from `ec2 describe-vpc-endpoint-services`.
