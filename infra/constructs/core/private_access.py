"""Whether an environment is a private deployment (``network.private_deployment``).

One switch, off by default (``network.private_deployment``). On, both front doors go
private together, because neither works alone:

* the shared REST API is a PRIVATE API Gateway endpoint, reached through the
  ``execute-api`` interface endpoint ``CoreStack`` creates;
* the web UI is served from S3 by an internal load balancer instead of CloudFront.

``app.py`` registers it per ``{prefix}-{env}`` with
:func:`register_private_deployment` before it creates that environment's stacks, the
same way it registers the subnet count (``constructs.core.vpc_import``). The reason is
the same too: a private API changes every Lambda that calls the shared API, in fourteen
stacks, and a prop threaded through each of them is a prop one of them forgets, which
here means a function that silently cannot reach the API.

The helpers below are the single place that turns the switch into names: the URL
callers use for the private API, and the core VPC a caller is attached to.
"""

from __future__ import annotations

from typing import Any

from aws_cdk import Aws, Fn, Stack
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_route53 as route53
from aws_cdk import aws_ssm as ssm

from constants import SSMPaths
from constructs import Construct
from constructs.core.vpc_import import core_vpc_subnet_attributes, subnet_count

_REGISTERED: dict[tuple[str, str], bool] = {}


def register_private_deployment(*, resource_prefix: str, environment: str, enabled: bool) -> None:
    """Record the switch for ``{prefix}-{env}``. Unregistered means off."""
    _REGISTERED[(resource_prefix, environment)] = enabled


def private_deployment(*, resource_prefix: str, environment: str) -> bool:
    """Whether ``{prefix}-{env}`` is a private deployment (off unless registered)."""
    return _REGISTERED.get((resource_prefix, environment), False)


def api_host(rest_api_id: str) -> str:
    """The REST API's own host name, ``<api-id>.execute-api.<region>.<suffix>``.

    The same name whether the API is public or private. A private API answers to it
    on the ``execute-api`` endpoint: inside the VPC through the private hosted zone
    :func:`alias_private_api_host` creates, and behind the private UI's load balancer
    as the ``Host`` header it rewrites to.
    """
    return f"{rest_api_id}.execute-api.{Aws.REGION}.{Aws.URL_SUFFIX}"


def alias_private_api_host(
    scope: Construct, *, rest_api_id: str, resource_prefix: str, environment: str
) -> route53.CfnRecordSet:
    """Make the private API's own host name resolve to its endpoint, inside the VPC.

    The ``execute-api`` endpoint has private DNS off, because with it on nothing in
    the VPC could reach the default name of any *public* API Gateway API in the
    Region. So the API's default name would not resolve at all. This creates a private
    hosted zone for exactly that one name and aliases it to the endpoint, which is
    the alternative AWS documents for this case.

    Why the default name matters, and not just any name that reaches the endpoint:
    every service caller binds its identity proof to the API by the first label of
    the host it calls (``caller_proof``), and ten copies of that code, some in
    published connector and node versions, cannot be changed. On the first deploy the
    endpoint-specific name (``<api-id>-<vpce-id>``) made STS refuse every proof.
    Keeping the usual URL keeps every caller, proof and URL builder unchanged.

    Names and ids come from the SSM parameters CoreStack writes.
    """
    vpc_id = ssm.StringParameter.value_for_string_parameter(
        scope, SSMPaths.core_vpc_id(resource_prefix, environment)
    )
    # "<hosted zone id>:<dns name>", the endpoint's regional entry.
    dns_entry = Fn.split(
        ":",
        ssm.StringParameter.value_for_string_parameter(
            scope, SSMPaths.private_api_vpc_endpoint_dns_entry(resource_prefix, environment)
        ),
        2,
    )
    host = api_host(rest_api_id)
    zone = route53.CfnHostedZone(
        scope,
        "PrivateApiZone",
        name=host,
        vpcs=[route53.CfnHostedZone.VPCProperty(vpc_id=vpc_id, vpc_region=Aws.REGION)],
        hosted_zone_config=route53.CfnHostedZone.HostedZoneConfigProperty(
            comment=f"{resource_prefix}-{environment} private REST API on its VPC endpoint"
        ),
    )
    return route53.CfnRecordSet(
        scope,
        "PrivateApiAlias",
        hosted_zone_id=zone.attr_id,
        name=host,
        type="A",
        alias_target=route53.CfnRecordSet.AliasTargetProperty(
            dns_name=Fn.select(1, dns_entry),
            hosted_zone_id=Fn.select(0, dns_entry),
            evaluate_target_health=False,
        ),
    )


def import_core_vpc(
    scope: Construct, construct_id: str, *, resource_prefix: str, environment: str
) -> ec2.IVpc:
    """The core VPC with its private subnets, read from the SSM parameters CoreStack writes."""
    return ec2.Vpc.from_vpc_attributes(
        scope,
        construct_id,
        vpc_id=ssm.StringParameter.value_for_string_parameter(
            scope, SSMPaths.core_vpc_id(resource_prefix, environment)
        ),
        **core_vpc_subnet_attributes(
            scope, resource_prefix=resource_prefix, environment=environment
        ),
    )


def import_core_lambda_sg(
    scope: Construct, construct_id: str, *, resource_prefix: str, environment: str
) -> ec2.ISecurityGroup:
    """The core Lambda security group, read from SSM. Rules on it are not changed here."""
    return ec2.SecurityGroup.from_security_group_id(
        scope,
        construct_id,
        ssm.StringParameter.value_for_string_parameter(
            scope, SSMPaths.core_lambda_sg_id(resource_prefix, environment)
        ),
        mutable=False,
    )


def grant_network_interface_access(role: iam.IRole | None) -> None:
    """Let a caller-supplied execution role manage a VPC function's network interfaces.

    CDK adds ``AWSLambdaVPCAccessExecutionRole`` only to a role it creates itself. A
    function that brings its own role (a shared permission class) and is moved into the
    VPC for the private API would otherwise fail to create with "The provided execution
    role does not have permissions to call CreateNetworkInterface on EC2". Added once
    per role; a shared role that was made for VPC functions already has it.
    """
    if role is None or getattr(role, "_medialake_vpc", False):
        return
    if getattr(role, "_medialake_private_api_vpc", False):
        return
    role.add_managed_policy(
        iam.ManagedPolicy.from_aws_managed_policy_name(
            "service-role/AWSLambdaVPCAccessExecutionRole"
        )
    )
    role._medialake_private_api_vpc = True  # type: ignore[attr-defined]


_STACK_VPC_ID = "PrivateApiStackVpc"
_STACK_SG_ID = "PrivateApiStackLambdaSg"


def private_api_vpc_kwargs(
    scope: Construct,
    *,
    resource_prefix: str,
    environment: str,
    role: iam.IRole | None = None,
) -> dict[str, Any]:
    """``lambda_.Function`` arguments that put a function in the VPC for a private API.

    For the functions built straight on ``lambda_.Function`` or a Media Lake construct,
    which LambdaFactory does not see. Empty while the API is public, so the call is
    safe to splat into every function that is handed the API's URL::

        lambda_.Function(self, "Fn", ..., **private_api_vpc_kwargs(
            self, resource_prefix=prefix, environment=env))

    The VPC and security group are imported once per stack and shared. Pass ``role``
    when the function is given its own execution role: CDK adds the network-interface
    policy only to roles it creates.
    """
    if not private_deployment(resource_prefix=resource_prefix, environment=environment):
        return {}
    grant_network_interface_access(role)
    stack = Stack.of(scope)
    vpc = stack.node.try_find_child(_STACK_VPC_ID) or import_core_vpc(
        stack, _STACK_VPC_ID, resource_prefix=resource_prefix, environment=environment
    )
    sg = stack.node.try_find_child(_STACK_SG_ID) or import_core_lambda_sg(
        stack, _STACK_SG_ID, resource_prefix=resource_prefix, environment=environment
    )
    return {
        "vpc": vpc,
        "vpc_subnets": ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
        "security_groups": [sg],
    }


def private_api_vpc_config(scope: Construct, *, resource_prefix: str, environment: str):
    """The same attachment as :func:`private_api_vpc_kwargs`, as a ``VpcConfig`` (or None).

    For the Media Lake constructs that take ``vpc_config`` instead of Lambda arguments.
    """
    kwargs = private_api_vpc_kwargs(scope, resource_prefix=resource_prefix, environment=environment)
    if not kwargs:
        return None
    # Imported here: constructs.compute imports this module through LambdaFactory.
    from constructs.compute.base_lambda import VpcConfig

    return VpcConfig(
        vpc=kwargs["vpc"], subnets=kwargs["vpc_subnets"], security_groups=kwargs["security_groups"]
    )


def runtime_network_environment(
    scope: Construct, *, resource_prefix: str, environment: str
) -> dict[str, str]:
    """Variables for a function that creates Lambda functions at run time.

    Connector workers and pipeline node functions are made with ``lambda:CreateFunction``
    and call the API. With a private API they must join the VPC too; the creator reads
    where from these (``shared_utilities.runtime_network``). Empty while the API is
    public, so creating code behaves exactly as before.
    """
    if not private_deployment(resource_prefix=resource_prefix, environment=environment):
        return {}
    stack = Stack.of(scope)
    vpc = stack.node.try_find_child(_STACK_VPC_ID) or import_core_vpc(
        stack, _STACK_VPC_ID, resource_prefix=resource_prefix, environment=environment
    )
    sg = stack.node.try_find_child(_STACK_SG_ID) or import_core_lambda_sg(
        stack, _STACK_SG_ID, resource_prefix=resource_prefix, environment=environment
    )
    return {
        "RUNTIME_LAMBDA_SUBNET_IDS": Fn.join(",", [s.subnet_id for s in vpc.private_subnets]),
        "RUNTIME_LAMBDA_SECURITY_GROUP_IDS": sg.security_group_id,
    }


def gateway_private_endpoint(
    scope: Construct, *, resource_prefix: str, environment: str, vpc: ec2.IVpc
) -> Any:
    """How an AgentCore gateway target reaches a private REST API, or None.

    The target keeps the API's own name in its OpenAPI server URL (TLS SNI and Host
    stay ``<api-id>.execute-api...``); AgentCore egresses into the VPC through a
    managed VPC Lattice resource gateway in the private subnets and sends the
    traffic to the ``routingDomain``, here the execute-api endpoint's regional DNS
    name. The API's resource policy then sees its own endpoint as the source. This is
    the pattern AWS documents for a private API Gateway target.
    """
    if not private_deployment(resource_prefix=resource_prefix, environment=environment):
        return None
    from aws_cdk import aws_bedrockagentcore as agentcore

    # CoreStack publishes "<hosted zone id>:<dns name>"; the name is the second part.
    dns_entry = ssm.StringParameter.value_for_string_parameter(
        scope, SSMPaths.private_api_vpc_endpoint_dns_entry(resource_prefix, environment)
    )
    # The resource gateway's own group. Without one AgentCore uses the VPC's default
    # security group, which here has no rules at all, and every tool call hung with
    # nothing reaching the API (found live). HTTPS out only, nothing in: the gateway
    # opens connections, and the execute-api endpoint admits the private subnets.
    group = ec2.SecurityGroup(
        scope,
        "GatewayPrivateEndpointSg",
        vpc=vpc,
        allow_all_outbound=False,
        description="Media Lake agent gateway - HTTPS to the private API endpoint",
    )
    group.add_egress_rule(ec2.Peer.any_ipv4(), ec2.Port.tcp(443), "execute-api endpoint")
    return agentcore.CfnGatewayTarget.PrivateEndpointProperty(
        managed_vpc_resource=agentcore.CfnGatewayTarget.ManagedVpcResourceProperty(
            vpc_identifier=vpc.vpc_id,
            subnet_ids=[s.subnet_id for s in vpc.private_subnets],
            endpoint_ip_address_type="IPV4",
            routing_domain=Fn.select(1, Fn.split(":", dns_entry)),
            security_group_ids=[group.security_group_id],
        )
    )


#: What a function created at run time in the VPC needs on its role (and so in the
#: permissions boundary of such roles). The backend writes the same list inline
#: (``shared_utilities.runtime_network.VPC_ACCESS_ACTIONS``); a test keeps them equal.
VPC_ACCESS_ACTIONS: tuple[str, ...] = (
    "ec2:CreateNetworkInterface",
    "ec2:DescribeNetworkInterfaces",
    "ec2:DescribeSubnets",
    "ec2:DeleteNetworkInterface",
    "ec2:AssignPrivateIpAddresses",
    "ec2:UnassignPrivateIpAddresses",
)

#: What a creator needs besides ``lambda:CreateFunction`` to create a function in a VPC:
#: Lambda checks the subnets and security groups with the caller's own rights.
RUNTIME_VPC_CREATOR_ACTIONS: tuple[str, ...] = (
    "ec2:DescribeSecurityGroups",
    "ec2:DescribeSubnets",
    "ec2:DescribeVpcs",
)


def endpoint_network_interface_ids(
    scope: Construct, parameter_name: str, *, resource_prefix: str, environment: str
) -> list[str]:
    """An interface endpoint's network interface ids, one per private subnet.

    ``parameter_name`` is one of the comma-separated lists CoreStack publishes. The
    length is the registered subnet count, which is also how many subnets CoreStack
    placed the endpoint in.
    """
    n = subnet_count(resource_prefix=resource_prefix, environment=environment)
    parts = Fn.split(",", ssm.StringParameter.value_for_string_parameter(scope, parameter_name), n)
    return [Fn.select(i, parts) for i in range(n)]
