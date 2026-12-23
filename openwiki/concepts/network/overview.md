---
type: Platform Concept
title: Network overview
description: How Media Lake is wired at the network level, with an index of the VPC, security group, port and traffic flow pages.
status: stable
id: concept-network-overview
relationships:
- type: relates_to
  target: concept-infrastructure-architecture
  evidence: inferred
---

# Network overview

How Media Lake is wired at the network level: the VPC, its subnets, every security
group rule, and every network path with its source, destination, protocol and port.

| Page | What it answers |
|---|---|
| [VPC and subnets](vpc-and-subnets.md) | Which subnets exist, their CIDRs, routes, NAT gateways and VPC endpoints, and what runs in each tier |
| [Security groups and ports](security-groups-and-ports.md) | Every security group, every rule, and the full port list |
| [Traffic flows](traffic-flows.md) | One diagram per flow: edge, API to data stores, egress, pipeline nodes, runtime models, satellite locations |
| [Existing VPC mode](existing-vpc.md) | What changes when Media Lake deploys into a customer VPC, and the deploy-time checks |
| [Connectivity matrix](connectivity-matrix.md) | One table of every path: source, destination, protocol, port, route and the control that allows it |
| [Internet egress](internet-egress.md) | What still needs internet with every VPC endpoint on, apart from pipeline executions |
| [Private deployment](private-access.md) | The one switch, `network.private_deployment`, that takes the REST API and the web UI off the public internet together |
| [Deployment review notes](review-notes.md) | Network questions raised in a deployment review, each traced to its cause in code |

## The network in one picture

```mermaid
flowchart LR
    user(["Browser or API client"])
    hooksrc(["External webhook sender"])
    ext(["Third-party HTTPS APIs"])

    subgraph edge["AWS edge and regional services, outside the VPC"]
        cf["CloudFront + WAF"]
        apigw["REST API + WAF"]
        ws["WebSocket API"]
        hooks["Hooks API + WAF"]
        cognito["Cognito + WAF"]
        s3[("S3 buckets")]
        lam["Lambdas outside the VPC"]
        agentcore["AgentCore runtimes and gateways"]
    end

    subgraph vpc["VPC"]
        subgraph private["Private subnets"]
            vlam["VPC Lambdas"]
            nodes["Fargate tasks and Batch GPU instances"]
            os[("OpenSearch")]
            nep[("Neptune")]
            vpce["VPC endpoints"]
        end
        subgraph public["Public subnets"]
            nat["NAT gateways"]
        end
        subgraph model["Isolated model subnets"]
            models["Runtime models"]
        end
    end

    user -->|"TCP 443, UDP 443"| cf
    user -->|"TCP 443 wss"| ws
    user -->|"TCP 443"| cognito
    user -->|"TCP 443"| agentcore
    hooksrc -->|"TCP 443"| hooks
    cf -->|"TCP 443"| s3
    cf -->|"TCP 443"| apigw
    cf -->|"TCP 443"| agentcore
    apigw --> lam
    apigw --> vlam
    hooks --> lam
    vlam -->|"TCP 443"| os
    vlam -->|"TCP 8182"| nep
    vlam -->|"TCP 443"| vpce
    nodes -->|"TCP 443"| vpce
    vlam -->|"any port"| nat
    nodes -->|"any port"| nat
    nat --> ext
    models -->|"TCP 443, S3 only"| s3
    lam -->|"TCP 443"| ext
```

## Things to know first

- **Two network modes.** By default `CoreStack` creates its own VPC. With
  `network.existing_vpc` in the deploy config it imports a customer VPC instead and
  creates only what is missing. Both modes are documented; where they differ the page
  says so.
- **Only TCP 443 and TCP 8182 cross a security group boundary inside the VPC.** HTTPS
  (443) reaches OpenSearch and the interface endpoints. Gremlin over HTTPS (8182)
  reaches Neptune. Nothing in the VPC accepts traffic from the internet.
- **Most compute is not in the VPC.** In the default configuration 74 of 367 Lambda
  functions are VPC-attached. They are the ones that talk to OpenSearch or Neptune.
  API Gateway, CloudFront, Cognito, AgentCore runtimes, CodeBuild projects and the
  other Lambdas run on AWS-managed networks.
- **More VPC endpoints are an option.** `network.endpoints` can add an interface
  endpoint for each other AWS service the private subnets call. They are off by
  default. See [VPC and subnets](vpc-and-subnets.md#additional-endpoints-off-by-default).
- **No VPC peering, Transit Gateway, VPN or network ACL is created, and no load balancer
  unless `network.private_deployment` is on.** A customer VPC may bring its own; Media Lake checks
  them but does not manage them. The default deployment is described on these pages.
  [Private deployment](private-access.md) covers the one optional switch that changes it.

## How this was produced

Every statement here is read from code or from synthesized CloudFormation.

- The stacks are synthesized with `infra/deploy-config.example.yaml`: once with no
  `network` block (a Media Lake-created VPC), once with `network.existing_vpc` set, and
  once with `network.endpoints: all`.
- Subnets, routes, endpoints, security group rules and the list of VPC-attached
  functions come from those templates. Counts (74 of 367 functions, 60 CodeBuild
  projects) are for that configuration and change with it.
- Resources created at runtime (SageMaker models, model Lambdas, Fargate tasks,
  satellite locations) are not in the templates. Their network settings were read from
  the code that creates them. Each page names the file.

To refresh after a network change, synthesize again (`make synth`) and compare the
`AWS::EC2::*` resources and each function's `VpcConfig` with these pages.

Names are written `<prefix>-<env>-...`, matching the `resource_prefix` and environment
of a deployment.

## Open questions

These came up while tracing paths. They are recorded here, not fixed.

1. **`agents-index` is not VPC-attached but targets OpenSearch.** The worker
   (`infra/constructs/domain/agents_service.py`, `_create_index_worker`) is described
   as "Projects agent META records into OpenSearch" and receives `OPENSEARCH_ENDPOINT`,
   yet it has no `VpcConfig`. The OpenSearch domain is VPC-only, and
   `infra/stacks/agents_service_stack.py` notes that its endpoint does not resolve
   from outside the VPC. Check whether this worker can reach the domain.
2. **`templates-deprovision-tenant` also receives `OPENSEARCH_ENDPOINT` without a
   `VpcConfig`.** Its handler does not reference OpenSearch directly, so the variable
   may be unused. Worth confirming.
3. **Private subnet 3 depends on the NAT gateway in AZ 1.** A Media Lake-created VPC
   has three AZs and two NAT gateways. An outage of AZ 1 removes internet egress for
   AZ 3 as well.
4. **Interface endpoint security groups in a Media Lake-created VPC admit the whole
   VPC CIDR on 443**, which includes the model subnets. Models still cannot reach
   them, because `ModelSg` allows egress only to the S3 prefix list. The existing-VPC
   mode uses a narrower rule (Lambda security group and private subnet CIDRs).
