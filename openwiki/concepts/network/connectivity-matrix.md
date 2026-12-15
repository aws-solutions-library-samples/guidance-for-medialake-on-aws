---
type: Platform Concept
title: Network connectivity matrix
description: Every network path in the platform with its source, destination, protocol, port, route and the control that allows it.
status: stable
id: concept-network-connectivity-matrix
---

# Connectivity matrix

Every network path in one place. "Allowed by" names the network control. IAM and
application authentication apply on top and are not listed.

Diagrams for these rows are in [Traffic flows](traffic-flows.md). Rules are in
[Security groups and ports](security-groups-and-ports.md).

## Map

```mermaid
flowchart LR
    A["A. Internet to edge"]
    B["B. Inside the VPC"]
    C["C. Private subnets outbound"]
    D["D. Model subnets"]
    E["E. Compute outside the VPC"]
    F["F. Deploy-time checks, existing VPC"]
    G["G. Satellite model location"]
    X["X. Paths that do not exist"]

    A --> E
    A --> B
    B --> C
    E --> D
    E --> G
    F --> C
```

## A. Internet to edge

| Id | Source | Destination | Protocol | Port | Path | Allowed by |
|---|---|---|---|---|---|---|
| A1 | Browser or client, IPv4 or IPv6 | CloudFront distribution | TCP (HTTP/2), UDP (HTTP/3) | 443 | Internet | CloudFront web ACL |
| A2 | Browser or client | CloudFront distribution | TCP | 80 | Internet | Redirected to 443 on UI, `/media/*`, `/v1/*`. Refused on `/mcp`, `/oauth/*`, `/.well-known/oauth-*` |
| A3 | CloudFront | UI hosting bucket | TCP | 443 | AWS network | Origin access control, bucket policy |
| A4 | CloudFront | Derived media bucket (`/media/proxy/*`, `/media/thumb/*`, `/media/tiles/*`) | TCP | 443 | AWS network | Origin access control, bucket policy |
| A5 | CloudFront | Display bucket (`/media/display/*`) | TCP | 443 | AWS network | Origin access control, bucket policy |
| A6 | CloudFront | REST API regional endpoint (`/v1/*`) | TCP | 443 | AWS network | TLS 1.2, `X-Origin-Verify` header, REST API web ACL |
| A7 | CloudFront | MCP OAuth front API (`/oauth/*`, `/.well-known/oauth-*`) | TCP | 443 | AWS network | TLS 1.2, `X-Origin-Verify` header |
| A8 | CloudFront | AgentCore external gateway (`/mcp`) | TCP | 443 | AWS network | TLS 1.2, gateway JWT authorizer |
| A9 | Browser | WebSocket API (`wss`) | TCP | 443 | Internet, direct | WebSocket authorizer |
| A10 | Browser | Cognito user pool API and hosted domain | TCP | 443 | Internet, direct | Cognito web ACL |
| A11 | Browser | AgentCore interface runtime | TCP | 443 | Internet, direct | Cognito bearer token |
| A12 | Browser | S3 presigned URLs (upload, download) | TCP | 443 | Internet, direct | URL signature |
| A13 | Browser | `fonts.googleapis.com`, `fonts.gstatic.com`, `api.iconify.design`, `api.simplesvg.com`, `api.unisvg.com` | TCP | 443 | Internet, direct | Content security policy |
| A14 | External webhook sender | Hooks API regional endpoint | TCP | 443 | Internet, direct | Hooks web ACL, per-endpoint secret |
| A15 | API Gateway (REST, WebSocket, Hooks) | Lambda functions | Lambda invoke | Not applicable | AWS-managed, not through the VPC | Lambda resource policy |

## B. Inside the VPC

| Id | Source | Destination | Protocol | Port | Path | Allowed by |
|---|---|---|---|---|---|---|
| B1 | VPC Lambdas (`LambdaSg`) | OpenSearch domain (`OpenSearchSg`) | TCP | 443 | Local route, private subnets | `OpenSearchSg` inbound from `LambdaSg` |
| B2 | VPC Lambdas (`LambdaSg`) | Neptune cluster (`NeptuneSG`) | TCP | 8182 | Local route, private subnets | `NeptuneSG` inbound from `LambdaSg` |
| B3 | VPC Lambdas (`LambdaSg`) | Secrets Manager interface endpoint | TCP | 443 | Local route, private DNS | Endpoint group inbound (VPC CIDR, or `LambdaSg` in a customer VPC) |
| B4 | VPC Lambdas (`LambdaSg`) | EventBridge interface endpoint | TCP | 443 | Local route, private DNS | Same as B3 |
| B5 | VPC Lambdas (`LambdaSg`) | EventBridge V2 interface endpoint | TCP | 443 | Local route, private DNS | Same as B3 |
| B6 | Fargate tasks, Batch GPU instances (`NodeTaskSg`) | Secrets Manager, EventBridge, EventBridge V2 interface endpoints | TCP | 443 | Local route, private DNS | Endpoint group inbound (VPC CIDR, or private subnet CIDRs in a customer VPC) |
| B7 | Any network interface in the VPC | VPC DNS resolver | UDP, TCP | 53 | Link-local | Not filtered by security groups |
| B8 | VPC Lambdas, Fargate tasks, Batch GPU instances | Additional interface endpoints, when turned on (SQS, KMS, STS and others) | TCP | 443 | Local route, private DNS | `EndpointSg` inbound from `LambdaSg` and the private subnet CIDRs |

## C. Private subnets outbound

| Id | Source | Destination | Protocol | Port | Path | Allowed by |
|---|---|---|---|---|---|---|
| C1 | VPC Lambdas, Fargate tasks, Batch GPU instances | S3 | TCP | 443 | S3 gateway endpoint | Route table entry; `LambdaSg` or `NodeTaskSg` outbound |
| C2 | VPC Lambdas, Fargate tasks, Batch GPU instances | DynamoDB | TCP | 443 | DynamoDB gateway endpoint | Route table entry; outbound rule |
| C3 | VPC Lambdas | Other AWS APIs: SQS, SSM, STS, KMS, CloudWatch Logs, Bedrock, Step Functions, Lambda, Cognito | TCP | 443 | NAT gateway, internet gateway | `LambdaSg` outbound all |
| C4 | VPC Lambdas | Shared REST API (signed service-to-service calls) | TCP | 443 | NAT gateway, internet gateway | `LambdaSg` outbound all |
| C5 | Fargate tasks, Batch GPU instances | ECR, CloudWatch Logs, Step Functions, other AWS APIs | TCP | 443 | NAT gateway, internet gateway | `NodeTaskSg` outbound all |
| C6 | Fargate tasks, Batch GPU instances | Third-party HTTPS APIs | TCP | 443 | NAT gateway, internet gateway | `NodeTaskSg` outbound all; `external_http` allows HTTPS to public addresses only |
| C7 | Private subnet 1 | Internet | Any | Any | NAT gateway 1 | Route `0.0.0.0/0` |
| C8 | Private subnet 2 | Internet | Any | Any | NAT gateway 2 | Route `0.0.0.0/0` |
| C9 | Private subnet 3 | Internet | Any | Any | NAT gateway 1 (other AZ) | Route `0.0.0.0/0` |
| C10 | NAT gateways (public subnets) | Internet | Any | Any | Internet gateway | Route `0.0.0.0/0` |

`LambdaSg` and `NodeTaskSg` allow every protocol and port outbound. The application
uses TCP 443, plus 8182 for Neptune.

With the additional endpoints turned on (`network.endpoints`), the AWS API calls in
rows C3 and C5 that have an endpoint use row B8 instead. Rows C4 and C6 do not change.

In a customer VPC, rows C3 to C9 use the customer's egress route instead of Media Lake
NAT gateways, and C1 and C2 use the customer's endpoints or egress when the Media Lake
endpoints are turned off.

## D. Model subnets

| Id | Source | Destination | Protocol | Port | Path | Allowed by |
|---|---|---|---|---|---|---|
| D1 | Runtime models (`ModelSg`) | `modelctl-artifacts` bucket | TCP | 443 | Restricted S3 gateway endpoint | `ModelSg` outbound to the S3 prefix list; endpoint policy |
| D2 | Runtime models (`ModelSg`) | Runtime data bucket | TCP | 443 | Restricted S3 gateway endpoint | Same as D1 |
| D3 | Runtime models (`ModelSg`) | Derived media bucket | TCP | 443 | Restricted S3 gateway endpoint | Same as D1 |

## E. Compute outside the VPC

| Id | Source | Destination | Protocol | Port | Path | Allowed by |
|---|---|---|---|---|---|---|
| E1 | Lambdas outside the VPC | AWS APIs: DynamoDB, S3, SQS, EventBridge, Bedrock, MediaConvert, Step Functions, SageMaker, ECS, Batch | TCP | 443 | AWS-managed network | IAM |
| E2 | Lambdas outside the VPC | Shared REST API (signed service-to-service calls) | TCP | 443 | AWS-managed network | SigV4, custom authorizer |
| E3 | Lambdas outside the VPC (connector workers, integrations, node functions) | Customer and third-party HTTPS endpoints | TCP | 443 | Internet | Application checks: HTTPS only, public addresses only, host allowlists per integration |
| E4 | `deploy_model` worker | SageMaker and Lambda APIs (create models with the model subnets and `ModelSg`) | TCP | 443 | AWS-managed network | IAM, permissions boundary |
| E5 | `ecs-dispatcher` Lambda | ECS `RunTask`, Batch `SubmitJob` | TCP | 443 | AWS-managed network | IAM |
| E6 | CodeBuild projects | ECR, S3, package and image registries | TCP | 443 | AWS-managed network, internet | IAM |
| E7 | AgentCore runtimes (network mode `PUBLIC`) | Bedrock, AgentCore gateway | TCP | 443 | AWS-managed network | IAM, gateway authorizer |
| E8 | AgentCore gateway | Shared REST API | TCP | 443 | AWS-managed network | Gateway target authentication |

## F. Deploy-time checks, existing VPC only

| Id | Source | Destination | Protocol | Port | Path | Allowed by |
|---|---|---|---|---|---|---|
| F1 | `NetworkLookup` Lambda (outside the VPC) | EC2 API: describe VPC, subnets, route tables, endpoints, NAT gateways, network ACLs, Transit Gateway routes | TCP | 443 | AWS-managed network | IAM, read-only |
| F2 | Egress probe Lambda in each private subnet (`LambdaSg`) | `sts.<region>.amazonaws.com` | TCP | 443 | Customer egress route | `LambdaSg` outbound; customer network |
| F3 | Egress probe Lambda in each private subnet (`LambdaSg`) | `checkip.amazonaws.com` | TCP | 443 | Customer egress route | `LambdaSg` outbound; customer network |
| F4 | S3 prefix list lookup (custom resource, both modes) | EC2 API `DescribeManagedPrefixLists` | TCP | 443 | AWS-managed network | IAM, read-only |

## G. Satellite model location

| Id | Source | Destination | Protocol | Port | Path | Allowed by |
|---|---|---|---|---|---|---|
| G1 | Home Models Service | Location `modelctl-gateway` and `modelctl-agent` Lambdas | TCP | 443 | Lambda API in the location region | Gateway: resource policy admits only the home Models Service role. Agent: a session on the model location role |
| G2 | `modelctl-gateway` Lambda (`GatewaySecurityGroup`) | SageMaker runtime interface endpoint (`RuntimeEndpointSecurityGroup`) | TCP | 443 | Local route in the location VPC | Inbound from `GatewaySecurityGroup`; endpoint policy allows `InvokeEndpointAsync` only |
| G3 | `modelctl-gateway` Lambda (`GatewaySecurityGroup`) | Location artifact and I/O buckets | TCP | 443 | Location S3 gateway endpoint | Outbound to the S3 prefix list; endpoint policy |
| G4 | Location runtime models (`ModelSecurityGroup`) | Location artifact and I/O buckets | TCP | 443 | Location S3 gateway endpoint | Outbound to the S3 prefix list; endpoint policy |
| G5 | Location event bus | Home status event bus | EventBridge | Not applicable | AWS-managed, cross-region rule target | Status delivery role |

## X. Paths that do not exist

These are worth stating because people ask.

| Id | Source | Destination | Why not |
|---|---|---|---|
| X1 | Internet | Anything in the VPC | No inbound rule from outside the VPC on any security group. No load balancer. No public IP on any workload |
| X2 | Fargate tasks, Batch GPU instances | OpenSearch, Neptune | `OpenSearchSg` and `NeptuneSG` admit only `LambdaSg` |
| X3 | Lambdas outside the VPC | OpenSearch, Neptune | Both have VPC-only endpoints |
| X4 | Runtime models | Internet, any AWS API other than S3, any other bucket | No route, `ModelSg` egress, endpoint policy |
| X5 | Runtime models | Interface endpoints, OpenSearch, Neptune | `ModelSg` outbound allows only the S3 prefix list |
| X6 | Anything | Runtime models over the VPC | `ModelSg` has no inbound rule. Invocation goes through service APIs |
| X7 | Home VPC | Satellite location VPC | No peering, Transit Gateway or VPN. Home uses AWS APIs |
| X8 | Any source | Any workload on SSH (22), RDP (3389) or a database port other than 8182 | No such rule exists |
