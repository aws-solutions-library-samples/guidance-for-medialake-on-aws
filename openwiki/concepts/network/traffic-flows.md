---
type: Platform Concept
title: Network traffic flows
description: One diagram per network flow, with the protocol and port on every arrow.
status: stable
id: concept-network-traffic-flows
---

# Traffic flows

One diagram per flow. Each arrow is labelled with protocol and port. The
[connectivity matrix](connectivity-matrix.md) lists the same paths as a table, with a
row id for each.

- [1. Edge: users and clients into the platform](#1-edge-users-and-clients-into-the-platform)
- [2. API request to the data stores](#2-api-request-to-the-data-stores)
- [3. Outbound from the private subnets](#3-outbound-from-the-private-subnets)
- [4. Pipeline node compute](#4-pipeline-node-compute)
- [5. Runtime models](#5-runtime-models)
- [6. Satellite model locations](#6-satellite-model-locations)
- [7. Compute outside the VPC](#7-compute-outside-the-vpc)

## 1. Edge: users and clients into the platform

Source: `infra/constructs/edge/frontend_site.py`, `infra/constructs/edge/rest_api.py`,
`infra/constructs/edge/websocket_api.py`, `infra/constructs/edge/mcp_access.py`,
`infra/stacks/webhooks_service_stack.py`, `infra/stacks/auth_stack.py`.

Nothing at the edge is in the VPC. All of it is HTTPS.

```mermaid
flowchart LR
    browser(["Browser"])
    mcp(["MCP client"])
    sender(["Webhook sender"])

    subgraph cfbox["CloudFront distribution, WAF scope CLOUDFRONT"]
        cf["HTTP/2 and HTTP/3<br/>IPv6 on"]
    end

    ui[("UI hosting bucket")]
    derived[("Derived media bucket")]
    display[("Display bucket")]
    rest["REST API, regional<br/>WAF"]
    oauth["MCP OAuth front API, regional"]
    extgw["AgentCore external gateway"]
    ws["WebSocket API"]
    cognito["Cognito user pool and domain<br/>WAF"]
    runtime["AgentCore interface runtime"]
    hooks["Hooks API, regional<br/>WAF"]
    s3direct[("S3 presigned URLs")]

    browser -->|"TCP 443, UDP 443<br/>TCP 80 redirects"| cf
    mcp -->|"TCP 443"| cf
    cf -->|"default path<br/>TCP 443, OAC"| ui
    cf -->|"/media/proxy, thumb, tiles<br/>TCP 443, OAC"| derived
    cf -->|"/media/display<br/>TCP 443, OAC"| display
    cf -->|"/v1/*<br/>TCP 443, X-Origin-Verify"| rest
    cf -->|"/oauth/*, /.well-known/oauth-*<br/>TCP 443, X-Origin-Verify"| oauth
    cf -->|"/mcp<br/>TCP 443"| extgw

    browser -->|"wss, TCP 443"| ws
    browser -->|"TCP 443"| cognito
    browser -->|"TCP 443, bearer token"| runtime
    browser -->|"TCP 443"| s3direct
    sender -->|"TCP 443"| hooks
```

| CloudFront path | Origin | Viewer policy | Origin protocol |
|---|---|---|---|
| Default (`index.html`) | UI hosting bucket | Redirect HTTP to HTTPS | HTTPS, origin access control |
| `/media/proxy/*`, `/media/thumb/*`, `/media/tiles/*` | Derived media bucket | Redirect HTTP to HTTPS | HTTPS, origin access control |
| `/media/display/*` | Display bucket | Redirect HTTP to HTTPS | HTTPS, origin access control |
| `/v1/*` | REST API (`execute-api`) | Redirect HTTP to HTTPS | HTTPS only, TLS 1.2, `X-Origin-Verify` header |
| `/oauth/*`, `/.well-known/oauth-*` | MCP OAuth front API, origin path `/prod` | HTTPS only | HTTPS only, TLS 1.2, `X-Origin-Verify` header |
| `/mcp` | AgentCore external gateway | HTTPS only | HTTPS only, TLS 1.2 |

Web ACLs:

| Web ACL | Protects | Rules |
|---|---|---|
| `<prefix>-<env>-cloudfront-waf` | CloudFront distribution | Common, known bad inputs and SQL injection managed rules; allow rule for hosted MCP client address ranges on the MCP paths; 10,000 requests per IP rate limit; 20 per IP on `/v1/password-reset/` |
| REST API web ACL | REST API stage `v1` | Common, known bad inputs and SQL injection managed rules |
| `<prefix>-<env>-cognito-waf` | Cognito user pool | Amazon IP reputation list; rate limit |
| Hooks web ACL | Hooks API stage `v1` | Common, known bad inputs, SQL injection and IP reputation managed rules; per-IP rate limit |

The WebSocket API has no web ACL. It has its own authorizer.

The REST API is a public regional endpoint. Requests that skip CloudFront lack the
`X-Origin-Verify` secret and are rejected in the Lambda layer
(`shared_utilities/origin_verify.py`).

The page's content security policy limits where the browser may connect:
`https://*.amazonaws.com`, `https://*.amazoncognito.com`, `wss://*.amazonaws.com`,
three icon APIs (`api.iconify.design`, `api.simplesvg.com`, `api.unisvg.com`) and
Google Fonts for styles and fonts.

## 2. API request to the data stores

Source: `infra/constructs/compute/lambda_factory.py` (`_build_vpc_config`),
`infra/constructs/data/search_platform.py`,
`infra/constructs/data/neptune/graph_platform.py`.

A VPC-attached API Lambda has a network interface in a private subnet. API Gateway
invokes it through the Lambda service, not through the VPC.

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser
    participant CF as CloudFront
    participant AG as REST API
    participant L as API Lambda<br/>private subnet, LambdaSg
    participant OS as OpenSearch<br/>OpenSearchSg
    participant N as Neptune<br/>NeptuneSG
    participant D as DynamoDB
    participant S as Secrets Manager

    B->>CF: HTTPS, TCP 443
    CF->>AG: HTTPS, TCP 443, X-Origin-Verify
    AG->>L: Lambda invoke (AWS-managed, not in VPC)
    L->>OS: HTTPS, TCP 443
    L->>N: HTTPS, TCP 8182
    L->>D: HTTPS, TCP 443 through the gateway endpoint
    L->>S: HTTPS, TCP 443 through the interface endpoint
    L-->>AG: response
    AG-->>CF: response
    CF-->>B: response
```

Only `LambdaSg` may open connections to OpenSearch (443) and Neptune (8182). Both
data stores live in the private subnets and have no public endpoint.

## 3. Outbound from the private subnets

Source: `infra/stacks/core_stack.py` (`_create_vpc`).

Applies to VPC Lambdas, Fargate tasks and Batch GPU instances. The destination decides
the path.

```mermaid
flowchart TD
    src["Private subnet workload<br/>LambdaSg or NodeTaskSg"]
    q1{"Destination?"}
    gw["Gateway endpoint<br/>route table entry"]
    ife["Interface endpoint<br/>private DNS, TCP 443"]
    local["Local route<br/>inside the VPC"]
    nat["NAT gateway<br/>public subnet"]
    igw["Internet gateway"]
    aws(["Other AWS APIs<br/>SQS, SSM, STS, KMS, Logs, Bedrock,<br/>API Gateway, ECR, Step Functions"])
    third(["Third-party HTTPS APIs"])

    src --> q1
    q1 -->|"S3 or DynamoDB"| gw
    q1 -->|"Secrets Manager, EventBridge,<br/>EventBridge V2"| ife
    q1 -->|"OpenSearch 443, Neptune 8182"| local
    q1 -->|"anything else"| nat
    nat --> igw
    igw -->|"TCP 443"| aws
    igw -->|"TCP 443"| third
```

Service-to-service calls between domains are signed HTTPS requests to the shared REST
API (`shared_utilities/service_urls.py`). From a VPC Lambda they are "anything else":
they leave through a NAT gateway and reach the regional API endpoint over the public
AWS network.

## 4. Pipeline node compute

Source: `infra/constructs/compute/ecs_node_cluster.py`,
`infra/constructs/compute/batch_gpu_node_compute.py`,
`backend/src/pipelines/workers/ecs_dispatcher/handler.py`,
`infra/stacks/pipelines_service_stack.py`.

Pipeline nodes run as Lambdas (outside the VPC), as Fargate tasks or as Batch GPU jobs.
Fargate tasks and GPU instances use the private subnets.

```mermaid
flowchart LR
    sfn["Step Functions<br/>pipeline execution"]
    disp["ecs-dispatcher Lambda<br/>outside the VPC"]
    ecsapi(["ECS and Batch APIs"])

    subgraph private["Private subnets, NodeTaskSg"]
        task["Fargate task<br/>awsvpc, no public IP"]
        gpu["Batch GPU instance<br/>IMDSv2 required"]
    end

    gwep["S3 and DynamoDB<br/>gateway endpoints"]
    ife["Interface endpoints<br/>TCP 443"]
    nat["NAT gateway"]
    ecr(["ECR, CloudWatch Logs,<br/>other AWS APIs"])
    third(["Third-party HTTPS APIs"])

    sfn -->|"invoke, wait for task token"| disp
    disp -->|"RunTask / SubmitJob<br/>TCP 443"| ecsapi
    ecsapi -.->|"starts"| task
    ecsapi -.->|"starts"| gpu
    task -->|"TCP 443"| gwep
    gpu -->|"TCP 443"| gwep
    task -->|"TCP 443"| ife
    gpu -->|"TCP 443"| ife
    task -->|"all ports allowed"| nat
    gpu -->|"all ports allowed"| nat
    nat -->|"TCP 443"| ecr
    nat -->|"TCP 443"| third
```

| Setting | Fargate tasks | Batch GPU instances |
|---|---|---|
| Subnets | Private subnets (`ECS_SUBNET_IDS` from SSM) | Private subnets |
| Security group | `NodeTaskSg` | `NodeTaskSg` |
| Public IP | Disabled | None |
| Inbound | None | None |
| Outbound | All | All |
| Instance metadata | Not applicable | IMDSv2 required |

Node code that calls a third party goes through `ctx.external_http`
(`layers/node-middleware-python/python/medialake_node_core/external_http.py`), which
enforces in code what the security group does not:

- HTTPS only.
- The host must resolve only to public addresses. Loopback, private, link-local
  (including `169.254.169.254`), carrier-grade NAT, multicast and reserved ranges are
  refused, on every redirect hop.
- A credential is sent only to hosts its binding allows.

## 5. Runtime models

Source: `infra/stacks/core_stack.py` (model subnets, `ModelSg`),
`infra/stacks/model_runtime_stack.py` (restricted endpoint),
`backend/src/models/runtime/drivers/sagemaker_async/driver.py`,
`backend/src/models/runtime/drivers/lambda_container/driver.py`.

Runtime models are created by the `deploy_model` worker, not by CDK. Each one is placed
in the isolated model subnets with `ModelSg`. A model that lacks those settings is never
created.

```mermaid
flowchart LR
    worker["deploy_model worker<br/>outside the VPC"]
    caller["Calling service or node"]
    sm(["SageMaker and Lambda APIs"])

    subgraph model["Isolated model subnets, ModelSg"]
        m["SageMaker async model<br/>or model Lambda"]
    end

    ep["Restricted S3 gateway endpoint"]
    art[("modelctl-artifacts bucket")]
    pipe[("Runtime data bucket")]
    der[("Derived media bucket")]
    blocked(["Internet, other AWS APIs,<br/>other buckets"])

    worker -->|"create with VpcConfig<br/>TCP 443"| sm
    caller -->|"InvokeEndpointAsync / Invoke<br/>TCP 443"| sm
    sm -.->|"runs"| m
    m -->|"TCP 443"| ep
    ep --> art
    ep --> pipe
    ep --> der
    m -. "no route, no rule" .-x blocked
```

Three independent controls keep a model container offline:

| Control | Effect |
|---|---|
| Route table | Local route and the restricted S3 endpoint only. No NAT, no internet gateway |
| `ModelSg` | No inbound. Outbound TCP 443 to the regional S3 prefix list only |
| Endpoint policy | Three buckets, five object actions |

Consequences that show up in the code:

- Models are invoked through the SageMaker and Lambda service APIs. Nothing connects
  to a model over the VPC.
- SageMaker async models set no SNS notification. There is no SNS endpoint in the model
  subnets, so a publish would time out. Completion is read from the S3 output and
  failure paths.
- Containers run with `HF_HUB_OFFLINE` and `TRANSFORMERS_OFFLINE` set, as defence in
  depth.

## 6. Satellite model locations

Source: `backend/src/models/runtime/foundation/template.py`,
`backend/src/models/runtime/location_code/modelctl_gateway/handler.py`,
`backend/src/models/runtime/location_code/modelctl_agent/handler.py`.

A runtime-model location in another region or account gets its own small VPC from a
CloudFormation template that the backend builds. It is not connected to the home VPC:
no peering, no Transit Gateway. Home reaches it through AWS APIs.

```mermaid
flowchart LR
    subgraph home["Home region"]
        ms["Models Service"]
        bus["Home status event bus"]
    end

    lamapi(["Lambda API in the location"])

    subgraph loc["Location VPC 10.80.0.0/16"]
        subgraph iso["Isolated subnets 10.80.0.0/24, 10.80.1.0/24"]
            gw["modelctl-gateway Lambda<br/>GatewaySecurityGroup"]
            smep["SageMaker runtime interface endpoint<br/>RuntimeEndpointSecurityGroup"]
            m["Runtime models<br/>ModelSecurityGroup"]
        end
        s3ep["S3 gateway endpoint<br/>2 location buckets"]
    end

    agent["modelctl-agent Lambda<br/>outside the location VPC"]
    locbus["Location event bus"]

    ms -->|"lambda:InvokeFunction<br/>TCP 443"| lamapi
    lamapi -.->|"runs"| gw
    lamapi -.->|"runs"| agent
    gw -->|"TCP 443"| smep
    gw -->|"TCP 443"| s3ep
    m -->|"TCP 443"| s3ep
    locbus -->|"EventBridge rule<br/>cross-region target"| bus
```

| Resource | Value |
|---|---|
| VPC CIDR | `10.80.0.0/16` by default (`FoundationInputs.vpc_cidr`) |
| Subnets | Two isolated `/24` subnets in the first two AZs. Route tables hold the local route only |
| S3 gateway endpoint | On both route tables. Policy allows only the location's artifact and I/O buckets |
| SageMaker runtime interface endpoint | Private DNS. Policy allows only `sagemaker:InvokeEndpointAsync` on the deployment's runtime endpoints |
| NAT gateway, internet gateway | None |

| Security group | Inbound | Outbound |
|---|---|---|
| `ModelSecurityGroup` | None | TCP 443 to the S3 prefix list |
| `GatewaySecurityGroup` | None | TCP 443 to the S3 prefix list; TCP 443 to `RuntimeEndpointSecurityGroup` |
| `RuntimeEndpointSecurityGroup` | TCP 443 from `GatewaySecurityGroup` | None (a loopback-only placeholder rule) |

The gateway Lambda has no function URL. Its resource policy admits only the home
Models Service role.

## 7. Compute outside the VPC

Most Lambdas, every CodeBuild project and the AgentCore runtimes run on AWS-managed
networks. Their traffic never enters the VPC, so no security group or route table
applies. IAM, resource policies and application checks are the controls.

```mermaid
flowchart LR
    lam["Lambdas outside the VPC<br/>API handlers, workers, node functions,<br/>connector workers"]
    cb["CodeBuild projects<br/>layers, node images, model images"]
    ac["AgentCore runtimes<br/>network mode PUBLIC"]

    aws(["AWS APIs<br/>DynamoDB, S3, SQS, EventBridge,<br/>Bedrock, MediaConvert, Step Functions"])
    api["Shared REST API<br/>signed service-to-service calls"]
    acgw["AgentCore gateway<br/>tool calls"]
    third(["Third-party and customer HTTPS endpoints<br/>connector sources, integrations, model providers"])
    reg(["Package and image registries"])

    lam -->|"TCP 443"| aws
    lam -->|"TCP 443, SigV4"| api
    lam -->|"TCP 443"| third
    cb -->|"TCP 443"| aws
    cb -->|"TCP 443"| reg
    ac -->|"TCP 443"| aws
    ac -->|"TCP 443"| acgw
    acgw -->|"TCP 443"| api
```

Which third-party hosts are contacted depends on what a deployment configures:
connector sources, integrations and the nodes used in its pipelines. The code limits
those calls to HTTPS on public addresses (flow 4).

A Lambda outside the VPC cannot reach OpenSearch or Neptune. See the open questions in
the [overview](overview.md#open-questions) for two functions where
that matters.
