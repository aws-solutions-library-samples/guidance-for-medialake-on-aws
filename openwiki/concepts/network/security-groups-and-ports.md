---
type: Platform Concept
title: Security groups and ports
description: Every security group, its inbound and outbound rules, and every port in use.
status: stable
id: concept-network-security-groups-and-ports
---

# Security groups and ports

Source: `infra/stacks/core_stack.py`, `infra/constructs/data/neptune/graph_platform.py`,
`infra/constructs/data/search_platform.py`,
`infra/constructs/compute/ecs_node_cluster.py`,
`infra/constructs/compute/batch_gpu_node_compute.py`, and the synthesized
`AWS::EC2::SecurityGroup*` resources.

## Who can talk to whom

```mermaid
flowchart LR
    lambda["LambdaSg<br/>VPC Lambdas"]
    node["NodeTaskSg<br/>Fargate tasks, Batch GPU instances"]
    model["ModelSg<br/>runtime models"]

    os["OpenSearchSg<br/>OpenSearch domain"]
    nep["NeptuneSG<br/>Neptune cluster"]
    ep["Interface endpoint groups<br/>Secrets Manager, EventBridge, EventBridge V2"]
    s3pl["Regional S3 prefix list"]
    any["0.0.0.0/0<br/>through NAT gateway or gateway endpoints"]

    lambda -->|"TCP 443"| os
    lambda -->|"TCP 8182"| nep
    lambda -->|"TCP 443"| ep
    node -->|"TCP 443"| ep
    lambda -->|"all protocols"| any
    node -->|"all protocols"| any
    model -->|"TCP 443"| s3pl
```

No arrow means no path. In particular:

- Nothing has an inbound rule from the internet.
- `NodeTaskSg` cannot reach OpenSearch or Neptune. Both admit only `LambdaSg`.
- `ModelSg` can reach only S3, and only through the restricted gateway endpoint.
- OpenSearch, Neptune and the endpoints never start a connection.

## Security groups

| Security group | Created in | Attached to |
|---|---|---|
| `LambdaSg` | `CoreStack` | Every VPC-attached Lambda. In existing-VPC mode also the egress probe Lambdas |
| `OpenSearchSg` | `CoreStack` | OpenSearch domain |
| `NeptuneSG` (`<prefix>-<env>-neptune`) | `DataPlaneStack` | Neptune cluster |
| `ModelSg` | `CoreStack` | SageMaker async models and model Lambdas in the model subnets |
| `NodeTaskSg` (`<prefix>-<env>-pipeline-node-tasks`) | `PipelinesServiceStack` | Pipeline node Fargate tasks and the Batch GPU compute environment |
| Secrets Manager endpoint group | `CoreStack` | Secrets Manager interface endpoint (Media Lake-created VPC) |
| EventBridge endpoint group | `CoreStack` | EventBridge interface endpoint (Media Lake-created VPC) |
| EventBridge V2 endpoint group | `CoreStack` | EventBridge V2 interface endpoint (Media Lake-created VPC) |
| `EndpointSg` | `CoreStack` | All Media Lake interface endpoints in existing-VPC mode. In both modes, the additional endpoints, when any is turned on |
| VPC default group | VPC | Nothing. All rules removed in a Media Lake-created VPC |

## Inbound rules

| Security group | Protocol | Port | Source | Purpose |
|---|---|---|---|---|
| `LambdaSg` | none | none | none | Lambdas accept no connections |
| `OpenSearchSg` | TCP | 443 | `LambdaSg` | HTTPS to the OpenSearch domain |
| `NeptuneSG` | TCP | 8182 | `LambdaSg` | Gremlin and openCypher over HTTPS, IAM-authenticated |
| `ModelSg` | none | none | none | Models are invoked through the SageMaker and Lambda service APIs, not over the VPC |
| `NodeTaskSg` | none | none | none | Tasks accept no connections |
| Endpoint groups (Media Lake-created VPC) | TCP | 443 | VPC CIDR `10.0.0.0/16` | HTTPS to the interface endpoints |
| `EndpointSg` | TCP | 443 | `LambdaSg` | HTTPS from Media Lake Lambdas |
| `EndpointSg` | TCP | 443 | Each Media Lake private subnet CIDR | HTTPS from Fargate tasks and Batch jobs |

## Outbound rules

| Security group | Protocol | Port | Destination | Purpose |
|---|---|---|---|---|
| `LambdaSg` | All | All | `0.0.0.0/0` | Data stores, VPC endpoints, and everything else through NAT |
| `NodeTaskSg` | All | All | `0.0.0.0/0` | Image pulls, S3, AWS APIs, third-party APIs |
| `ModelSg` | TCP | 443 | Regional S3 managed prefix list | Model artifacts and input/output objects |
| `OpenSearchSg` | none | none | none | Outbound disabled |
| `NeptuneSG` | none | none | none | Outbound disabled |
| Endpoint groups (Media Lake-created VPC) | All | All | `0.0.0.0/0` | CDK default. Endpoints do not start connections |
| `EndpointSg` | none | none | none | Outbound disabled |

"Outbound disabled" appears in the template as one placeholder rule, ICMP to
`255.255.255.255/32`, which matches no traffic. CDK writes it so that EC2 does not add
its default allow-all rule.

`ModelSg` egress is written inline on the security group for the same reason: a
separate egress resource would leave EC2's default allow-all rule in place.

## Every port in use

| Port | Protocol | Where | Used for |
|---|---|---|---|
| 443 | TCP | Everywhere | HTTPS: CloudFront, API Gateway, WebSocket (`wss`), Cognito, S3, every AWS API, OpenSearch, VPC endpoints, third-party APIs |
| 443 | UDP | Viewer to CloudFront | HTTP/3 (QUIC). The distribution enables HTTP/2 and HTTP/3 |
| 80 | TCP | Viewer to CloudFront | Redirected to HTTPS on the UI, `/media/*` and `/v1/*` paths. Refused on `/mcp`, `/oauth/*` and `/.well-known/oauth-*` |
| 8182 | TCP | `LambdaSg` to Neptune | Graph queries over HTTPS |
| 53 | UDP and TCP | Any VPC network interface to the VPC resolver | DNS. Not filtered by security groups |
| 1024 to 65535 | TCP | Return traffic | Matters only for network ACLs in a customer VPC. Security groups are stateful |

No other port is opened anywhere. There is no SSH (22), no database port other than
8182, and no load balancer listener.

## Network ACLs

Media Lake creates none. A Media Lake-created VPC keeps the default ACL, which allows
all traffic.

In a customer VPC the deploy-time check requires each private subnet's ACL to allow
outbound TCP 443 and inbound TCP 1024 to 65535 for public addresses. See
[Existing VPC mode](existing-vpc.md).

## Encryption in transit

| Path | Setting |
|---|---|
| Viewer to CloudFront | HTTPS; HTTP is redirected or refused |
| CloudFront to API Gateway, MCP OAuth API, AgentCore gateway | `https-only`, TLS 1.2 |
| CloudFront to S3 | HTTPS with origin access control (SigV4) |
| Lambda to OpenSearch | HTTPS enforced, minimum TLS 1.2 (`Policy-Min-TLS-1-2-2019-07`), node-to-node encryption on |
| Lambda to Neptune | HTTPS on 8182 with IAM authentication |
| Node code to third-party APIs | HTTPS only (`medialake_node_core/external_http.py`) |
