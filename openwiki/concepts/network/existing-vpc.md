---
type: Platform Concept
title: Existing VPC mode
description: What changes when Media Lake deploys into a customer VPC, the deploy-time network checks and the egress the customer network must allow.
status: stable
id: concept-network-existing-vpc
---

# Existing VPC mode

Source: `infra/config/models/network_models.py`, `infra/stacks/core_stack.py`
(`_import_vpc`, `_create_existing_vpc_endpoints`, `_create_egress_probe`),
`infra/custom_resources/network_lookup/` (`checks.py`, `handler.py`, `probe.py`),
`infra/deploy-config.example.yaml`, `cicd/medialake-advanced.yaml`.

With `network.existing_vpc` set, Media Lake deploys into a customer VPC. It creates no
VPC, no public subnet, no NAT gateway and no internet gateway.

## Who provides what

```mermaid
flowchart TB
    subgraph cust["Customer VPC, customer-owned"]
        egress["Customer egress<br/>NAT gateway, Transit Gateway,<br/>firewall or appliance"]

        subgraph priv["2 or 3 customer private subnets, one per AZ"]
            lam["VPC Lambdas<br/>LambdaSg"]
            nodes["Fargate tasks, Batch GPU<br/>NodeTaskSg"]
            os[("OpenSearch<br/>OpenSearchSg")]
            nep[("Neptune<br/>NeptuneSG")]
            ife["Media Lake interface endpoints<br/>EndpointSg"]
            probe["Egress probe Lambdas<br/>LambdaSg, deploy time only"]
        end

        subgraph model["Model subnets, one per private-subnet AZ<br/>customer-supplied or created by Media Lake"]
            m["Runtime models<br/>ModelSg"]
        end

        gw["Gateway endpoints S3, DynamoDB<br/>on the private route tables"]
        ms3["Restricted S3 gateway endpoint<br/>on the model route tables"]
    end

    internet(["Internet and AWS public endpoints"])

    lam -->|"TCP 443"| os
    lam -->|"TCP 8182"| nep
    lam -->|"TCP 443"| ife
    nodes -->|"TCP 443"| ife
    lam -.->|"S3, DynamoDB"| gw
    nodes -.->|"S3, DynamoDB"| gw
    lam -->|"0.0.0.0/0"| egress
    nodes -->|"0.0.0.0/0"| egress
    probe -->|"TCP 443"| egress
    egress --> internet
    m -->|"TCP 443"| ms3
```

| Item | Media Lake-created VPC | Existing VPC |
|---|---|---|
| VPC, internet gateway, NAT gateways, public subnets | Created | Customer's. Not created, not changed |
| Private subnets | 3 created (`/22`) | 2 or 3 supplied by id, each in a different AZ |
| Internet egress for private subnets | 2 NAT gateways | Customer's route: NAT gateway, Transit Gateway, firewall endpoint, appliance |
| Model subnets | 3 created (`/24`) | Supplied by id, or created by Media Lake from free blocks of the VPC CIDR (`/24` by default, down to `/28`), tagged `medialake:model-subnet`. With `models_use_private_subnets: true`, none: the private subnets are used, each `/26` or larger |
| Model route tables | Created with the subnets | Created with the subnets, local route only. A supplied model subnet must already be isolated. With `models_use_private_subnets`, the private route tables |
| S3 and DynamoDB gateway endpoints | Always, on public and private route tables | Optional per service, on the private route tables only |
| Secrets Manager, EventBridge, EventBridge V2 interface endpoints | Always | Optional per service |
| Interface endpoint security group | One per endpoint, 443 from the VPC CIDR | One shared `EndpointSg`, 443 from `LambdaSg` and from each private subnet CIDR |
| Additional interface endpoints (SQS, KMS, STS and 29 more) | Off by default; `network.endpoints` turns them on | Off by default; same setting, in the same mapping as the standard keys |
| Restricted model S3 endpoint | Always | Always, except with `models_use_private_subnets` (a route table takes one S3 gateway endpoint, and the private ones may already have one) |
| `LambdaSg`, `OpenSearchSg`, `ModelSg`, `NeptuneSG`, `NodeTaskSg` | Created | Created in the customer VPC, same rules |
| VPC flow log | Always | Off by default (`network.flow_logs: true` turns it on) |
| Default security group | Rules removed | Untouched |
| Teardown | VPC removed with the stack | The customer VPC is never torn down (`/core/network/mode` = `existing`) |

Security group rules and ports are the same in both modes, apart from the endpoint
group. See [Security groups and ports](security-groups-and-ports.md).

## Configuration

```yaml
network:
  existing_vpc:
    vpc_id: vpc-0abc1234def567890
    private_subnet_ids: [subnet-0aaa..., subnet-0bbb..., subnet-0ccc...]
    # Optional. Omit to let Media Lake create the model subnets.
    model_subnet_ids: [subnet-0ddd..., subnet-0eee..., subnet-0fff...]
    # model_subnet_cidrs: [10.0.100.0/24, 10.0.101.0/24, 10.0.102.0/24]
    # model_subnet_mask: 24          # 24 to 28
    # models_use_private_subnets: true   # instead of the three settings above
  endpoints:          # true (default), false, all, or per service
    s3: false
    dynamodb: true
    secrets_manager: true
    eventbridge: true
    eventbridge_v2: true
  flow_logs: false
```

Set an endpoint to `false` when the VPC already has one for that service. With an
endpoint off and none in the VPC, that traffic uses the customer's egress route.

`make network-discover` lists VPCs and subnets and prints a block to paste.
`make validate-config` runs the same checks as the deploy, before the deploy.

## Deploy-time checks

`CoreStack` runs two custom resources before it creates anything in the customer VPC.
If either fails, the stack rolls back and leaves nothing behind.

```mermaid
flowchart TD
    start(["CoreStack deploy starts"])
    lookup["NetworkLookup Lambda<br/>outside the VPC<br/>EC2 Describe APIs, TCP 443"]
    c1{"VPC exists?<br/>DNS settings OK?"}
    c2{"Private subnets:<br/>distinct AZs, internet route,<br/>ACL allows 443 out and<br/>1024-65535 back?"}
    c3{"Model subnets isolated,<br/>or free CIDR blocks found?"}
    c4{"No clash with<br/>existing endpoints?"}
    create["Create security groups,<br/>model subnets, endpoints"]
    probe["One egress probe Lambda<br/>per private subnet, LambdaSg"]
    p1{"DNS lookup and TLS handshake<br/>TCP 443 succeed?"}
    rest["Create the remaining resources"]
    fail(["Stack fails with the reason<br/>and how to fix it"])

    start --> lookup --> c1
    c1 -->|"yes"| c2
    c2 -->|"yes"| c3
    c3 -->|"yes"| c4
    c4 -->|"yes"| create --> probe --> p1
    p1 -->|"yes"| rest
    c1 -->|"no"| fail
    c2 -->|"no"| fail
    c3 -->|"no"| fail
    c4 -->|"no"| fail
    p1 -->|"no"| fail
```

### What the lookup checks

| Check | Passes when | Otherwise |
|---|---|---|
| VPC | The VPC exists in this account and region | Fail |
| DNS | `enableDnsSupport` is on. With interface endpoints, `enableDnsHostnames` is on too | Fail. Warn if DNS support is off but custom DNS servers are set |
| Private subnets | Each exists in the VPC, in a distinct AZ | Fail |
| Internet route | The route that matches public IPv4 addresses points at a working target | See the table below |
| Network ACL | Outbound TCP 443 and inbound TCP 1024 to 65535 are allowed for public addresses | Fail |
| Supplied model subnets | One per private-subnet AZ; own route table; no default route; no gateway endpoint on it | Fail |
| Created model subnets | Free blocks of the requested size exist in the VPC CIDR | Fail |
| Models in the private subnets (`models_use_private_subnets`) | Each private subnet is `/26` or larger. Model subnets are neither resolved nor allocated | Fail when too small. Always one warning: no restricted model S3 endpoint |
| Requested endpoints | The VPC has no endpoint for the same service already (a gateway endpoint on the private route tables, or an interface endpoint with private DNS) | Fail. Set that service to `false` to use the existing one |
| Endpoints turned off | The customer's endpoint for that service is usable from the private subnets | Warn when there is none: that traffic uses internet egress |

How the internet route is judged (`classify_route`):

| Route target | Result |
|---|---|
| Public NAT gateway, available, whose own subnet routes to an internet gateway | Pass |
| Transit Gateway with an active route for public IPv4 | Pass |
| Firewall or Gateway Load Balancer endpoint | Pass |
| Cloud WAN core network, virtual private gateway, network appliance, NAT instance, Outposts local gateway | Warn. The probe decides |
| No route, blackhole route, local route, private NAT gateway, internet gateway (the subnet is public), VPC peering connection, carrier gateway | Fail |

### What the egress probe does

Source: `infra/custom_resources/network_lookup/probe.py`.

| Property | Value |
|---|---|
| Where it runs | One Lambda in each private subnet, with `LambdaSg` |
| Destinations | `sts.<region>.amazonaws.com` and `checkip.amazonaws.com` |
| Test | DNS lookup, then a TLS handshake on TCP 443, 6-second timeout |
| Reports | `dns` or `connect` as the failing stage, so the error says what to fix |

## Egress the customer network must allow

From the private subnets, when a matching endpoint is not present:

| Destination | Protocol and port | Needed for |
|---|---|---|
| AWS service endpoints in the deployment region | TCP 443 | Every AWS API without a VPC endpoint: SQS, SSM, STS, KMS, CloudWatch Logs, Bedrock, Step Functions, API Gateway, ECR, Lambda and others |
| S3 and DynamoDB | TCP 443 | Only if their gateway endpoints are turned off and the VPC has none |
| Secrets Manager, EventBridge | TCP 443 | Only if their interface endpoints are turned off and the VPC has none |
| Third-party HTTPS APIs | TCP 443 | Pipeline nodes and integrations that call external services |
| VPC DNS resolver or the customer's DNS servers | UDP and TCP 53 | Name resolution |
| Return traffic | TCP 1024 to 65535 inbound in the network ACL | Replies to the connections above |

A customer firewall that filters by hostname must allow the AWS endpoints for the
services in use and the third-party hosts its pipelines call.

The model subnets need no egress. They must have none. The exception is
`models_use_private_subnets: true`: models then sit in the private subnets beside their
egress route, and only `ModelSg` (HTTPS to the S3 prefix list) and the model roles hold
them back.
