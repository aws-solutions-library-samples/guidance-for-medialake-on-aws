---
type: Platform Concept
title: Network review notes
description: Network questions raised in a deployment review, each traced to its cause in code.
status: stable
id: concept-network-review-notes
---

# Network review notes

Questions raised about the network during a deployment review, each traced to the code
that causes it. Resource names are written with placeholders.

## Summary

| # | Note | Verdict |
|---|---|---|
| 1 | Interface endpoint security groups allow all outbound traffic | Real. Harmless, and easy to close |
| 2 | The Lambda security group allows all outbound traffic | Real. By design |
| 3 | The pipeline node task security group allows all outbound traffic | Real. By design |
| 4 | Why is internet required? | By default only five AWS services have VPC endpoints. More can be turned on |
| 5 | The OpenSearch security group has a strange ICMP egress rule | Not a bug. A CDK placeholder that matches nothing |
| 6 | CodeBuild Lambda compute is not available in every region | Not a network item. Handled by a fallback |

## 1. Interface endpoint security groups allow all outbound

**Seen on:** `<prefix>-<env>-CoreStack-VpcSecretsManagerEndpointSecurityGroup...`,
`...VpcEventBridgeEndpointSecurityGroup...`,
`...VpcEventBridgeV2EndpointSecurityGroup...`.

**Cause:** `infra/stacks/core_stack.py`, `_create_vpc`. The three
`vpc.add_interface_endpoint(...)` calls pass no security group, so CDK creates one per
endpoint with its defaults: inbound TCP 443 from the VPC CIDR, outbound everything.

**Effect:** None in practice. An interface endpoint answers connections and never
starts one, so its outbound rule is not used.

**If it should be closed:** the existing-VPC path in the same file already does it. It
uses one `EndpointSg` with `allow_all_outbound=False`. The additional endpoints use
that same group in both modes. The three standard interface endpoints of a Media
Lake-created VPC still have their own groups.

## 2. The Lambda security group allows all outbound

**Seen on:** `<prefix>-<env>-CoreStack-LambdaSg...`.

**Cause:** `infra/stacks/core_stack.py`, `LambdaSg`, `allow_all_outbound=True`.

**Why:** VPC Lambdas call OpenSearch (443), Neptune (8182), the VPC endpoints (443)
and many AWS APIs that have no endpoint in this VPC. See
[Internet egress](internet-egress.md) for the list.

**If it should be narrowed:** the code reviewed opens only TCP 443 and TCP 8182 from
these functions, so the rule could be limited to those ports. Limiting destinations
needs more VPC endpoints first.

## 3. The pipeline node task security group allows all outbound

**Seen on:** `<prefix>-<env>-pipeline-node-tasks`.

**Cause:** `infra/constructs/compute/ecs_node_cluster.py`, `NodeTaskSg`,
`allow_all_outbound=True`. The Batch GPU compute environment uses the same group.

**Why:** Tasks pull images from ECR, write logs, call AWS APIs and call third-party
APIs chosen by the pipeline. The group has no inbound rule.

**What limits it instead:** node code reaches third parties through
`ctx.external_http`, which allows HTTPS to public addresses only and refuses private,
loopback and link-local targets.

## 4. Why is internet required?

**Cause:** `infra/stacks/core_stack.py` creates endpoints for S3, DynamoDB, Secrets
Manager, EventBridge and EventBridge V2 only. Calls to any other AWS service from the
private subnets leave through a NAT gateway. So do signed service-to-service calls to
the shared REST API, and third-party calls from pipeline nodes.

**What can be done:** `network.endpoints` can turn on an interface endpoint for each
of those AWS services (off by default). Egress is still needed for the shared REST API
and third-party APIs.

**Detail:** [Internet egress](internet-egress.md) lists every destination and what
would have to change to remove the need.

## 5. OpenSearch security group: ICMP egress to 255.255.255.255/32

**Seen as:** one outbound rule, protocol ICMP, type 252, code 86, destination
`255.255.255.255/32`.

**Cause:** `infra/stacks/core_stack.py`, `OpenSearchSg`, `allow_all_outbound=False`.

**Why it looks like that:** EC2 adds an allow-all outbound rule to any security group
created with no outbound rules. To prevent that, CDK writes one rule that can match no
traffic. This is that rule. It means "outbound is closed".

**Also appears on:** the Neptune security group
(`infra/constructs/data/neptune/graph_platform.py`) and `EndpointSg` in existing VPC
mode.

**Not affected:** `ModelSg` sets its single real egress rule inline (TCP 443 to the S3
prefix list), so it has no placeholder.

## 6. CodeBuild Lambda compute not available in a region

**Seen as:** a deploy failing with "LambdaCompute feature is not supported in region".

**Not a network item.** It concerns the compute type of the CodeBuild projects that
build layers and packages.

**Cause and current state:** `infra/constants/_regions.py`,
`Regions.CODEBUILD_LAMBDA_COMPUTE`, lists the regions that offer it.
`infra/constructs/compute/python_build_environment.py` uses Lambda compute in those
regions and falls back to an EC2 standard image elsewhere.

## Related findings from the code review

Found while tracing paths, not raised in the review. Listed in the
[overview](overview.md#open-questions):

- `agents-index` targets OpenSearch but is not VPC-attached.
- Private subnet 3 uses the NAT gateway in AZ 1.
- Interface endpoint groups admit the whole VPC CIDR on 443 in a Media Lake-created
  VPC.
