"""CDK stack for core shared infrastructure.

Deploys:
- KMS encryption key with rotation
- VPC with public, private and isolated model subnets across 3 AZs
- Gateway VPC endpoints (S3, DynamoDB) on the public and private route tables only
- Interface VPC endpoints (Secrets Manager, EventBridge)
- Additional interface VPC endpoints for the other AWS services the private subnets
  call, only when ``network.endpoints`` asks for them
- Security groups for Lambda, OpenSearch and runtime models
- VPC Flow Logs to CloudWatch
- SSM parameters for cross-stack references

With ``existing_network`` set (existing-VPC design) it
creates no VPC: it imports the customer's VPC and private subnets after a deploy-time
lookup checks them, creates isolated model subnets there unless the customer supplies
them, creates only the endpoints the config asks for, runs an egress probe in every
private subnet, and adds a flow log only when asked.

"""

from dataclasses import dataclass, field
from typing import cast

import aws_cdk as cdk
from aws_cdk import CustomResource, Duration, Stack
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sns_subscriptions as sns_subscriptions
from aws_cdk import aws_ssm as ssm
from aws_cdk import custom_resources as cr

from constants import VPC, CloudWatch, EventsV2, PlatformObservability, SSMPaths, VpcEndpoints
from constructs._cdk import Construct
from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)
from constructs.core import (
    DEFAULT_SERVICE_PRINCIPALS,
    EncryptedTopic,
    ServiceLinkedRoles,
    ServiceLinkedRolesProps,
)
from constructs.core.service_linked_roles import (
    PRIVATE_DEPLOYMENT_SERVICE_PRINCIPALS,
)
from constructs.data.artifacts_bucket import ArtifactsBucketConstruct, ArtifactsBucketProps
from constructs.data.centralized_logs_bucket import (
    CentralizedLogsBucket,
    CentralizedLogsBucketProps,
)
from constructs.data.location_service import LocationServiceMap
from repo_paths import repo_path

#: The lookup / probe handler and the probe function share this asset directory.
NETWORK_LOOKUP_ENTRY = ("infra", "custom_resources", "network_lookup")
#: Endpoint config key -> (construct id, interface service) for interface endpoints.
_INTERFACE_ENDPOINTS = {
    "secrets_manager": (
        "SecretsManagerEndpoint",
        ec2.InterfaceVpcEndpointAwsService.SECRETS_MANAGER,
    ),
    "eventbridge": ("EventBridgeEndpoint", ec2.InterfaceVpcEndpointAwsService.EVENTBRIDGE),
}
#: Additional endpoints per deploy-time placement lookup. A custom resource response is
#: limited to 4 KB, and each endpoint returns up to three subnet ids.
_ENDPOINT_LOOKUP_BATCH = 11
#: Tag on the model subnets CoreStack creates in a customer VPC (read by the lookup on a
#: re-run, so it keeps their CIDRs). Same value as checks.MODEL_SUBNET_TAG.
MODEL_SUBNET_TAG = "medialake:model-subnet"


@dataclass
class ExistingNetworkProps:
    """``network.existing_vpc`` from the config, as plain values (no Pydantic in stacks)."""

    vpc_id: str
    private_subnet_ids: list[str]
    model_subnet_ids: list[str] = field(default_factory=list)
    model_subnet_cidrs: list[str] = field(default_factory=list)
    model_subnet_mask: int = 24
    #: ``models_use_private_subnets``: the private subnets double as the model subnets.
    models_use_private_subnets: bool = False
    #: Endpoint config keys to create (``network_models.ENDPOINT_SERVICES`` order).
    endpoints: list[str] = field(default_factory=list)
    flow_logs: bool = False

    @property
    def creates_model_subnets(self) -> bool:
        return not self.model_subnet_ids and not self.models_use_private_subnets

    @property
    def model_subnets_mode(self) -> str:
        """``/core/network/model-subnets``: ``created``, ``existing`` or ``shared``."""
        if self.models_use_private_subnets:
            return "shared"
        return "created" if self.creates_model_subnets else "existing"


@dataclass
class CoreStackProps:
    """Properties for CoreStack."""

    environment: str
    resource_prefix: str
    removal_policy: cdk.RemovalPolicy = cdk.RemovalPolicy.RETAIN
    #: Build output is rebuilt on every deploy, so unlike the logs bucket it is deleted
    #: with the stack.
    artifacts_removal_policy: cdk.RemovalPolicy = cdk.RemovalPolicy.DESTROY
    vpc_flow_log_retention: logs.RetentionDays | None = None
    #: Optional e-mail subscribed to the platform alarm topic (Q10 A). The
    #: recipient confirms the subscription once.
    alarm_email: str | None = None
    #: Deploy into this customer VPC instead of creating one.
    existing_network: ExistingNetworkProps | None = None
    #: Additional interface endpoints to create, in a created or an existing VPC
    #: (``constants.VpcEndpoints.EXTRA`` keys). None by default.
    extra_endpoints: list[str] = field(default_factory=list)
    #: ``network.private_deployment``: create the interface endpoints the private REST
    #: API answers on and the internal UI load balancer forwards to. Off by default.
    private_deployment: bool = False


class CoreStack(Stack):
    """Stack for core shared infrastructure."""

    def __init__(
        self, scope: Construct, construct_id: str, props: CoreStackProps, **kwargs
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # Account-level service-linked roles, FIRST — before any resource that
        # needs one. OpenSearch refuses to place a VPC domain without its SLR,
        # and a fresh account has none, so a first deploy into one rolled
        # DataPlaneStack back on exactly that. Creating them here (idempotently
        # — existing roles are skipped, never a failure) mirrors what
        # cicd/medialake.yaml already does for pipeline-managed deployments.
        # CoreStack is the root of the stack graph, so every consumer of these
        # services deploys after this.
        # network.private_deployment adds a load balancer and puts the agent runtimes
        # and the gateway's targets in the VPC; a fresh account has none of their
        # service-linked roles. Unchanged (no props) for every other deployment.
        extra_principals = PRIVATE_DEPLOYMENT_SERVICE_PRINCIPALS if props.private_deployment else ()
        self._service_linked_roles = ServiceLinkedRoles(
            self,
            "ServiceLinkedRoles",
            props=(
                ServiceLinkedRolesProps(
                    service_principals=(*DEFAULT_SERVICE_PRINCIPALS, *extra_principals)
                )
                if extra_principals
                else None
            ),
        )

        # KMS Key
        kms_key = kms.Key(
            self,
            "MasterKey",
            enable_key_rotation=True,
            removal_policy=props.removal_policy,
            description="Media Lake master key",
        )
        kms.Alias(
            self,
            "MasterKeyAlias",
            # {prefix}-{environment} keeps two environments sharing an account
            # from colliding on the alias name.
            alias_name=f"alias/{props.resource_prefix}-{props.environment}-key",
            target_key=kms_key,
        )

        # Grant CloudWatch Logs permission to use the KMS key
        kms_key.grant_encrypt_decrypt(
            cdk.aws_iam.ServicePrincipal(
                f"logs.{Stack.of(self).region}.amazonaws.com",
                conditions={
                    "ArnLike": {
                        "kms:EncryptionContext:aws:logs:arn": f"arn:aws:logs:{Stack.of(self).region}:{Stack.of(self).account}:*"
                    }
                },
            )
        )
        # Let CloudWatch alarms publish to topics encrypted with this key (the
        # platform alarm topic, the connector health topic). Without it every
        # alarm action on those topics fails with a KMS error.
        kms_key.add_to_resource_policy(
            cdk.aws_iam.PolicyStatement(
                sid="AllowCloudWatchAlarmsToPublishToEncryptedTopics",
                principals=[cdk.aws_iam.ServicePrincipal("cloudwatch.amazonaws.com")],
                actions=["kms:Decrypt", "kms:GenerateDataKey*"],
                resources=["*"],
                conditions={"StringEquals": {"aws:SourceAccount": Stack.of(self).account}},
            )
        )

        existing = props.existing_network
        network_lookup: CustomResource | None = None
        self._network_handler: lambda_.Function | None = None
        self._network_provider: CustomResourceProvider | None = None
        self._endpoint_sg: ec2.SecurityGroup | None = None
        #: Additional endpoints asked for that this Region does not offer.
        self.skipped_endpoints: list[str] = []
        egress_probe: CustomResource | None = None
        if existing is None:
            vpc, model_subnets = self._create_vpc()
        else:
            vpc, model_subnets, network_lookup = self._import_vpc(props, existing)

        # Lambda Security Group
        lambda_sg = ec2.SecurityGroup(
            self,
            "LambdaSg",
            vpc=vpc,
            allow_all_outbound=True,
            description="Default SG for Media Lake Lambdas",
        )

        # OpenSearch Security Group
        opensearch_sg = ec2.SecurityGroup(
            self,
            "OpenSearchSg",
            vpc=vpc,
            allow_all_outbound=False,
            description="OpenSearch domain - HTTPS from Lambda",
        )
        opensearch_sg.add_ingress_rule(peer=lambda_sg, connection=ec2.Port.tcp(443))

        # Runtime-model Security Group: no ingress, and the only egress is HTTPS
        # to the regional S3 managed prefix list. Shared by
        # SageMaker async models and model Lambdas in the model subnets.
        model_sg = ec2.SecurityGroup(
            self,
            "ModelSg",
            vpc=vpc,
            allow_all_outbound=False,
            description="Media Lake runtime models - HTTPS to S3 only",
        )
        # Inline on the L1, deliberately not add_egress_rule: the prefix-list id
        # is a deploy-time token, which CDK cannot inline, so add_egress_rule
        # emits a standalone AWS::EC2::SecurityGroupEgress AND drops the deny-all
        # placeholder. The group would then be created with no inline egress and
        # EC2's default allow-all-outbound rule would survive beside the 443 rule.
        # Only an inline SecurityGroupEgress makes EC2 remove that default.
        model_sg_cfn = cast(ec2.CfnSecurityGroup, model_sg.node.default_child)
        model_sg_cfn.add_property_override(
            "SecurityGroupEgress",
            [
                {
                    "IpProtocol": "tcp",
                    "FromPort": 443,
                    "ToPort": 443,
                    "DestinationPrefixListId": self._s3_managed_prefix_list_id(),
                    "Description": "HTTPS to the regional S3 managed prefix list",
                }
            ],
        )

        if existing is not None and network_lookup is not None:
            # Nothing is created in the customer VPC until the lookup has passed.
            for sg in (lambda_sg, opensearch_sg, model_sg):
                sg.node.add_dependency(network_lookup)
            self._create_existing_vpc_endpoints(vpc, existing, lambda_sg, network_lookup)
            egress_probe = self._create_egress_probe(
                props, existing, vpc, lambda_sg, network_lookup
            )

        if props.extra_endpoints:
            self._create_extra_endpoints(props, vpc, lambda_sg, network_lookup)

        if props.private_deployment:
            self._create_private_access_endpoints(props, vpc, lambda_sg, network_lookup)

        # VPC Flow Logs. Always on for a Media Lake-created VPC; opt-in on a customer VPC,
        # which usually has the customer's own.
        if existing is None or existing.flow_logs:
            flow_log_retention = props.vpc_flow_log_retention or CloudWatch.days_to_retention(
                CloudWatch.DEFAULT_INFRA_RETENTION_DAYS
            )
            flow_log_group = logs.LogGroup(
                self,
                "FlowLogGroup",
                retention=flow_log_retention,
                encryption_key=kms_key,
                removal_policy=props.removal_policy,
            )
            flow_log = ec2.FlowLog(
                self,
                "VpcFlowLog",
                resource_type=ec2.FlowLogResourceType.from_vpc(vpc),
                destination=ec2.FlowLogDestination.to_cloud_watch_logs(flow_log_group),
                traffic_type=ec2.FlowLogTrafficType.ALL,
            )
            if network_lookup is not None:
                flow_log.node.add_dependency(network_lookup)

        # Platform alarm sink. Every managed-queue dead-letter alarm and every
        # per-service Lambda/API alarm publishes here, so there is exactly one
        # place to subscribe for "something is wrong". Before this topic existed
        # the only SNS topic in the platform was the connector health topic, which
        # is why 22 of 27 dead-letter queues had no alarm at all: there was
        # nowhere for one to go.
        #
        # It lives in CoreStack because it is the earliest tier every other stack
        # can depend on, and it is published to SSM so a service stack can attach
        # an alarm action without a cross-stack construct reference.
        alarm_topic = EncryptedTopic(
            self,
            "PlatformAlarmTopic",
            topic_name=f"{props.resource_prefix}-{props.environment}-"
            f"{PlatformObservability.ALARM_TOPIC_NAME}",
            display_name=f"Media Lake platform alarms ({props.environment})",
            master_key=kms_key,
            allow_cloudwatch_alarms=True,
        )
        if props.alarm_email:
            alarm_topic.add_subscription(sns_subscriptions.EmailSubscription(props.alarm_email))

        # Centralized logs bucket. Created here in CoreStack — the earliest tier
        # every other stack can depend on — so that data/artifact buckets in
        # later stacks can send S3 server access logs to it. Consumers resolve it
        # by deterministic name via CentralizedLogsBucket.from_ssm_lookup (no
        # CloudFormation export / cross-stack reference), matching the SSM-only
        # convention used across the app.
        self._logs_bucket = CentralizedLogsBucket(
            self,
            "LogsBucket",
            props=CentralizedLogsBucketProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
                auto_delete_objects=props.removal_policy == cdk.RemovalPolicy.DESTROY,
            ),
        )

        # Build output for layers, connectors, node Lambdas and node content. Created here
        # because layers are built (LayerBuildStack) before DataPlaneStack exists.
        self._artifacts_bucket = ArtifactsBucketConstruct(
            self,
            "ArtifactsBucket",
            props=ArtifactsBucketProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.artifacts_removal_policy,
            ),
        )
        # The access-logging aspect points this bucket at the logs bucket by name, which
        # CloudFormation cannot see as a dependency inside this stack.
        self._artifacts_bucket.bucket.node.default_child.node.add_dependency(
            self._logs_bucket.bucket.node.default_child
        )

        if network_lookup is not None:
            # A rejected network (lookup) or a failed egress probe must leave nothing
            # behind, so the customer can fix the network and simply deploy again.
            # Resources with a Retain policy survive a rollback, and these two are
            # named deterministically, so a second deploy would fail on "already
            # exists". Create them only after both checks have passed.
            for retained in (kms_key, self._logs_bucket.bucket):
                retained.node.default_child.node.add_dependency(network_lookup)
                if egress_probe is not None:
                    retained.node.default_child.node.add_dependency(egress_probe)

        # Public attributes
        self.vpc = vpc
        self.lambda_sg = lambda_sg
        self.opensearch_sg = opensearch_sg
        self.model_sg = model_sg
        self.model_subnets = model_subnets
        self.kms_key = kms_key
        self.alarm_topic = alarm_topic
        self.logs_bucket = self._logs_bucket.bucket
        self.artifacts_bucket = self._artifacts_bucket.bucket

        # SSM Parameters
        ssm.StringParameter(
            self,
            "VpcIdParam",
            parameter_name=SSMPaths.core_vpc_id(props.resource_prefix, props.environment),
            string_value=vpc.vpc_id,
        )
        ssm.StringParameter(
            self,
            "PrivateSubnetIdsParam",
            parameter_name=SSMPaths.core_private_subnet_ids(
                props.resource_prefix, props.environment
            ),
            string_value=",".join([s.subnet_id for s in vpc.private_subnets]),
        )
        ssm.StringParameter(
            self,
            "PrivateSubnetAzsParam",
            parameter_name=SSMPaths.core_private_subnet_azs(
                props.resource_prefix, props.environment
            ),
            # SAME ORDER as PrivateSubnetIdsParam above: consuming stacks pair the
            # two lists by index, and AZ names like `us-east-1a` are per-account
            # aliases that cannot be derived from the region.
            string_value=",".join([s.availability_zone for s in vpc.private_subnets]),
        )
        ssm.StringParameter(
            self,
            "LambdaSgIdParam",
            parameter_name=SSMPaths.core_lambda_sg_id(props.resource_prefix, props.environment),
            string_value=lambda_sg.security_group_id,
        )
        ssm.StringParameter(
            self,
            "OpenSearchSgIdParam",
            parameter_name=SSMPaths.core_opensearch_sg_id(props.resource_prefix, props.environment),
            string_value=opensearch_sg.security_group_id,
        )
        # Model network. All three lists are emitted from the same ordered
        # model_subnets, so index i of each refers to the same subnet.
        ssm.StringParameter(
            self,
            "ModelSubnetIdsParam",
            parameter_name=SSMPaths.core_model_subnet_ids(props.resource_prefix, props.environment),
            string_value=",".join([s.subnet_id for s in model_subnets]),
        )
        ssm.StringParameter(
            self,
            "ModelSubnetAzsParam",
            parameter_name=SSMPaths.core_model_subnet_azs(props.resource_prefix, props.environment),
            string_value=",".join([s.availability_zone for s in model_subnets]),
        )
        ssm.StringParameter(
            self,
            "ModelRouteTableIdsParam",
            parameter_name=SSMPaths.core_model_route_table_ids(
                props.resource_prefix, props.environment
            ),
            string_value=",".join([s.route_table.route_table_id for s in model_subnets]),
        )
        ssm.StringParameter(
            self,
            "ModelSgIdParam",
            parameter_name=SSMPaths.core_model_sg_id(props.resource_prefix, props.environment),
            string_value=model_sg.security_group_id,
        )
        ssm.StringParameter(
            self,
            "KmsKeyArnParam",
            parameter_name=SSMPaths.core_kms_key_arn(props.resource_prefix, props.environment),
            string_value=kms_key.key_arn,
        )
        if existing is not None:
            # Read by cleanup: a customer VPC is never torn down.
            ssm.StringParameter(
                self,
                "NetworkModeParam",
                parameter_name=SSMPaths.core_network_mode(props.resource_prefix, props.environment),
                string_value="existing",
            )
            ssm.StringParameter(
                self,
                "NetworkModelSubnetsParam",
                parameter_name=SSMPaths.core_network_model_subnets(
                    props.resource_prefix, props.environment
                ),
                string_value=existing.model_subnets_mode,
            )
        ssm.StringParameter(
            self,
            "PlatformAlarmTopicArnParam",
            parameter_name=PlatformObservability.SSMPaths.alarm_topic_arn(
                props.resource_prefix, props.environment
            ),
            string_value=alarm_topic.topic_arn,
        )

        # Amazon Location Service basemap for the entity-view map card. Publishes
        # the map name + a scoped API key to SSM; the UI exports Lambda reads them
        # into aws-exports.json so MapLibre can render real tiles.
        LocationServiceMap(
            self,
            "LocationBasemap",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

    def _create_vpc(self) -> tuple[ec2.IVpc, list[ec2.ISubnet]]:
        """Media Lake's own VPC: 3 AZs of public, private and isolated model subnets."""
        # VPC
        vpc = ec2.Vpc(
            self,
            "Vpc",
            ip_addresses=ec2.IpAddresses.cidr(VPC.CIDR_BLOCK),
            max_azs=VPC.AZ_COUNT,
            nat_gateways=2,
            subnet_configuration=[
                ec2.SubnetConfiguration(
                    name="Public",
                    subnet_type=ec2.SubnetType.PUBLIC,
                    cidr_mask=VPC.PUBLIC_SUBNET_MASK,
                ),
                ec2.SubnetConfiguration(
                    name="Private",
                    subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS,
                    cidr_mask=VPC.PRIVATE_SUBNET_MASK,
                ),
                # Runtime models. Isolated: no NAT/IGW route. Their
                # only egress is the restricted S3 gateway endpoint that
                # ModelRuntimeStack attaches to these route tables.
                ec2.SubnetConfiguration(
                    name=VPC.MODEL_SUBNET_GROUP_NAME,
                    subnet_type=ec2.SubnetType.PRIVATE_ISOLATED,
                    cidr_mask=VPC.MODEL_SUBNET_MASK,
                ),
            ],
        )
        model_subnets = vpc.select_subnets(subnet_group_name=VPC.MODEL_SUBNET_GROUP_NAME).subnets

        # Gateway VPC Endpoints. Selection is explicit so the general endpoints
        # never reach the model route tables: a model route table must carry only
        # the restricted S3 endpoint, otherwise this endpoint's broader policy
        # would give model containers a path to any bucket.
        general_gateway_subnets = [
            ec2.SubnetSelection(subnet_type=ec2.SubnetType.PUBLIC),
            ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
        ]
        vpc.add_gateway_endpoint(
            "S3Endpoint",
            service=ec2.GatewayVpcEndpointAwsService.S3,
            subnets=general_gateway_subnets,
        )
        vpc.add_gateway_endpoint(
            "DynamoDBEndpoint",
            service=ec2.GatewayVpcEndpointAwsService.DYNAMODB,
            subnets=general_gateway_subnets,
        )

        # Interface VPC Endpoints
        vpc.add_interface_endpoint(
            "SecretsManagerEndpoint",
            service=ec2.InterfaceVpcEndpointAwsService.SECRETS_MANAGER,
            private_dns_enabled=True,
        )
        vpc.add_interface_endpoint(
            "EventBridgeEndpoint",
            service=ec2.InterfaceVpcEndpointAwsService.EVENTBRIDGE,
            private_dns_enabled=True,
        )
        # EventsV2 has its own endpoint (``eventsv2.<region>.amazonaws.com``). Without
        # this, every in-VPC publish to the V2 bus leaves through the NAT gateways.
        if EventsV2.supported(self.region):
            vpc.add_interface_endpoint(
                "EventBridgeV2Endpoint",
                service=ec2.InterfaceVpcEndpointService(
                    f"com.amazonaws.{self.region}.{EventsV2.VPC_ENDPOINT_SERVICE}", 443
                ),
                private_dns_enabled=True,
            )
        return vpc, model_subnets

    def _import_vpc(
        self, props: CoreStackProps, existing: ExistingNetworkProps
    ) -> tuple[ec2.IVpc, list[ec2.ISubnet], CustomResource]:
        """The customer VPC, after the deploy-time lookup has checked it."""
        n = len(existing.private_subnet_ids)
        # The lookup checks the additional endpoints too: private DNS on the VPC, and
        # no endpoint of the customer's that already answers the same name.
        endpoints = (
            self._wanted_endpoints(existing)
            + VpcEndpoints.split_by_offer(props.extra_endpoints, self.region)[0]
        )
        handler_fn = self._network_lookup_function(existing_vpc=True)
        handler_fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="DescribeNetwork",
                actions=[
                    "ec2:DescribeVpcs",
                    "ec2:DescribeVpcAttribute",
                    "ec2:DescribeDhcpOptions",
                    "ec2:DescribeSubnets",
                    "ec2:DescribeRouteTables",
                    "ec2:DescribeVpcEndpoints",
                    "ec2:DescribeSecurityGroups",
                    "ec2:DescribeNatGateways",
                    "ec2:DescribeNetworkAcls",
                    "ec2:DescribeTransitGatewayAttachments",
                    "ec2:SearchTransitGatewayRoutes",
                ],
                # Describe* and SearchTransitGatewayRoutes support no resource scoping
                # that covers a VPC and everything in it.
                resources=["*"],
            )
        )
        lookup = CustomResource(
            self,
            "NetworkLookup",
            service_token=self._network_lookup_token(),
            resource_type="Custom::MediaLakeNetworkLookup",
            properties={
                "Action": "lookup",
                "Region": self.region,
                "VpcId": existing.vpc_id,
                "PrivateSubnetIds": existing.private_subnet_ids,
                "ModelSubnetIds": existing.model_subnet_ids,
                "ModelSubnetCidrs": existing.model_subnet_cidrs,
                "ModelSubnetMask": str(existing.model_subnet_mask),
                "ModelsUsePrivateSubnets": "true"
                if existing.models_use_private_subnets
                else "false",
                "Endpoints": endpoints,
                "ResourcePrefix": props.resource_prefix,
                "Environment": props.environment,
            },
        )
        azs = [lookup.get_att_string(f"PrivateAz{i}") for i in range(n)]
        vpc = ec2.Vpc.from_vpc_attributes(
            self,
            "Vpc",
            vpc_id=existing.vpc_id,
            vpc_cidr_block=lookup.get_att_string("VpcCidr"),
            availability_zones=azs,
            private_subnet_ids=list(existing.private_subnet_ids),
            private_subnet_route_table_ids=[
                lookup.get_att_string(f"PrivateRouteTable{i}") for i in range(n)
            ],
            private_subnet_ipv4_cidr_blocks=[
                lookup.get_att_string(f"PrivateCidr{i}") for i in range(n)
            ],
        )

        model_subnets: list[ec2.ISubnet] = []
        if existing.models_use_private_subnets:
            # Models run beside everything else, so the model SSM lists name the private
            # subnets and route tables; ModelRuntimeStack then skips its restricted S3
            # endpoint, which those route tables cannot take.
            model_subnets = list(vpc.private_subnets)
        elif existing.creates_model_subnets:
            name = f"{props.resource_prefix}-{props.environment}"
            for i in range(n):
                subnet = ec2.CfnSubnet(
                    self,
                    f"ModelSubnet{i}",
                    vpc_id=existing.vpc_id,
                    cidr_block=lookup.get_att_string(f"ModelCidr{i}"),
                    availability_zone=azs[i],
                    map_public_ip_on_launch=False,
                    tags=[
                        cdk.CfnTag(key="Name", value=f"{name}-model-{i + 1}"),
                        cdk.CfnTag(key=MODEL_SUBNET_TAG, value="true"),
                    ],
                )
                # Only the local route: the restricted S3 gateway endpoint that
                # ModelRuntimeStack attaches is these subnets' only way out.
                route_table = ec2.CfnRouteTable(
                    self,
                    f"ModelRouteTable{i}",
                    vpc_id=existing.vpc_id,
                    tags=[cdk.CfnTag(key="Name", value=f"{name}-model-{i + 1}")],
                )
                ec2.CfnSubnetRouteTableAssociation(
                    self,
                    f"ModelRouteTableAssociation{i}",
                    subnet_id=subnet.ref,
                    route_table_id=route_table.ref,
                )
                model_subnets.append(
                    ec2.Subnet.from_subnet_attributes(
                        self,
                        f"ModelSubnetRef{i}",
                        subnet_id=subnet.ref,
                        availability_zone=azs[i],
                        route_table_id=route_table.ref,
                    )
                )
        else:
            for i, subnet_id in enumerate(existing.model_subnet_ids):
                model_subnets.append(
                    ec2.Subnet.from_subnet_attributes(
                        self,
                        f"ModelSubnetRef{i}",
                        subnet_id=subnet_id,
                        availability_zone=lookup.get_att_string(f"ModelAz{i}"),
                        route_table_id=lookup.get_att_string(f"ModelRouteTable{i}"),
                    )
                )
        cdk.CfnOutput(
            self,
            "NetworkLookupWarnings",
            value=lookup.get_att_string("Warnings"),
            description="Existing-VPC checks that passed with a warning (empty when none)",
        )
        return vpc, model_subnets, lookup

    def _wanted_endpoints(self, existing: ExistingNetworkProps) -> list[str]:
        """Configured endpoints this region can have (EventsV2 is not in every region)."""
        return [
            key
            for key in existing.endpoints
            if key != "eventbridge_v2" or EventsV2.supported(self.region)
        ]

    def _create_existing_vpc_endpoints(
        self,
        vpc: ec2.IVpc,
        existing: ExistingNetworkProps,
        lambda_sg: ec2.ISecurityGroup,
        lookup: CustomResource,
    ) -> None:
        """Only the endpoints the config asks for, on the private subnets only."""
        wanted = self._wanted_endpoints(existing)
        private = [ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS)]
        if "s3" in wanted:
            vpc.add_gateway_endpoint(
                "S3Endpoint", service=ec2.GatewayVpcEndpointAwsService.S3, subnets=private
            )
        if "dynamodb" in wanted:
            vpc.add_gateway_endpoint(
                "DynamoDBEndpoint",
                service=ec2.GatewayVpcEndpointAwsService.DYNAMODB,
                subnets=private,
            )
        interface: list[tuple[str, ec2.IInterfaceVpcEndpointService]] = [
            _INTERFACE_ENDPOINTS[key] for key in ("secrets_manager", "eventbridge") if key in wanted
        ]
        if "eventbridge_v2" in wanted:
            interface.append(
                (
                    "EventBridgeV2Endpoint",
                    ec2.InterfaceVpcEndpointService(
                        f"com.amazonaws.{self.region}.{EventsV2.VPC_ENDPOINT_SERVICE}", 443
                    ),
                )
            )
        if not interface:
            return
        endpoint_sg = self._endpoint_security_group(vpc, lambda_sg, lookup)
        for construct_id, service in interface:
            vpc.add_interface_endpoint(
                construct_id,
                service=service,
                private_dns_enabled=True,
                subnets=private[0],
                security_groups=[endpoint_sg],
                open=False,
            )

    def _endpoint_security_group(
        self, vpc: ec2.IVpc, lambda_sg: ec2.ISecurityGroup, lookup: CustomResource | None
    ) -> ec2.SecurityGroup:
        """One group for the interface endpoints Media Lake creates, made on first use."""
        if self._endpoint_sg is None:
            # HTTPS from everything Media Lake runs in the private subnets (Lambdas, ECS
            # tasks, Batch jobs), and nothing else in the VPC.
            endpoint_sg = ec2.SecurityGroup(
                self,
                "EndpointSg",
                vpc=vpc,
                allow_all_outbound=False,
                description="Media Lake interface endpoints - HTTPS from the Media Lake subnets",
            )
            if lookup is not None:
                endpoint_sg.node.add_dependency(lookup)
            endpoint_sg.add_ingress_rule(lambda_sg, ec2.Port.tcp(443), "Media Lake Lambdas")
            for subnet in vpc.private_subnets:
                endpoint_sg.add_ingress_rule(
                    ec2.Peer.ipv4(subnet.ipv4_cidr_block),
                    ec2.Port.tcp(443),
                    "Media Lake private subnet",
                )
            self._endpoint_sg = endpoint_sg
        return self._endpoint_sg

    def _create_private_access_endpoints(
        self,
        props: CoreStackProps,
        vpc: ec2.IVpc,
        lambda_sg: ec2.ISecurityGroup,
        lookup: CustomResource | None,
    ) -> None:
        """The interface endpoints behind ``network.private_deployment``.

        * An ``execute-api`` endpoint. The REST API (ApiStack) becomes a PRIVATE API
          whose resource policy admits this endpoint only.
        * An S3 interface endpoint. The internal UI load balancer (UIStack) forwards
          to its network interfaces, and the UI bucket's policy admits this endpoint
          only. The S3 *gateway* endpoint cannot do this job: a load balancer can only
          target addresses, and a gateway endpoint has none.
        * A ``bedrock-agentcore`` endpoint, for the AI assistant's stream.

        Private DNS is off on all three. For ``execute-api`` that is deliberate: with it on,
        nothing in the VPC could reach the default name of any public API Gateway API
        in the Region. ApiStack instead aliases this one API's own host name to the
        endpoint in a private hosted zone (the option AWS documents for keeping public
        APIs reachable), so callers in the VPC use the API's usual URL. For S3 it keeps
        every other S3 call in the VPC on the gateway endpoint.

        The API endpoint sits behind the shared endpoint security group (HTTPS from the
        Media Lake Lambdas and private subnets, which is where the load balancer
        lives); the S3 one has its own. Ids, the DNS entry and network interface ids go
        to SSM for ApiStack and UIStack.
        """
        endpoint_sg = self._endpoint_security_group(vpc, lambda_sg, lookup)
        subnets = ec2.SubnetSelection(subnets=vpc.private_subnets)

        def _publish(construct_id: str, parameter_name: str, value: str, what: str) -> None:
            ssm.StringParameter(
                self,
                construct_id,
                parameter_name=parameter_name,
                string_value=value,
                description=what,
            )

        # The REST API's endpoint. Only the VPC reaches it (the shared endpoint group):
        # browsers and clients on the allowed networks call the API through the load
        # balancer's /v1 rule, not at this endpoint.
        api_endpoint = ec2.InterfaceVpcEndpoint(
            self,
            "ExecuteApiEndpoint",
            vpc=vpc,
            service=ec2.InterfaceVpcEndpointAwsService.APIGATEWAY,
            private_dns_enabled=False,
            subnets=subnets,
            security_groups=[endpoint_sg],
            open=False,
        )
        if lookup is not None:
            api_endpoint.node.add_dependency(lookup)
        _publish(
            "PrivateApiEndpointIdParam",
            SSMPaths.private_api_vpc_endpoint_id(props.resource_prefix, props.environment),
            api_endpoint.vpc_endpoint_id,
            "execute-api interface endpoint of the private REST API",
        )
        _publish(
            "PrivateApiEndpointDnsEntryParam",
            SSMPaths.private_api_vpc_endpoint_dns_entry(props.resource_prefix, props.environment),
            # The first entry is the regional name; the rest are per zone.
            cdk.Fn.select(0, api_endpoint.vpc_endpoint_dns_entries),
            "Regional DNS entry of the execute-api endpoint (hosted zone id:dns name)",
        )
        _publish(
            "PrivateApiEndpointEniIdsParam",
            SSMPaths.private_api_vpc_endpoint_eni_ids(props.resource_prefix, props.environment),
            cdk.Fn.join(",", api_endpoint.vpc_endpoint_network_interface_ids),
            "Network interface ids of the execute-api endpoint (comma-separated)",
        )

        # The UI's S3 endpoint. Its own group, not the shared one: the load balancer's
        # health check is on port 80 (the AWS pattern), and only this endpoint should
        # open it.
        s3_endpoint_sg = ec2.SecurityGroup(
            self,
            "PrivateUiS3EndpointSg",
            vpc=vpc,
            allow_all_outbound=False,
            description="Media Lake private UI S3 endpoint - HTTP and HTTPS from the subnets",
        )
        if lookup is not None:
            s3_endpoint_sg.node.add_dependency(lookup)
        for subnet in vpc.private_subnets:
            for port in (80, 443):
                s3_endpoint_sg.add_ingress_rule(
                    ec2.Peer.ipv4(subnet.ipv4_cidr_block),
                    ec2.Port.tcp(port),
                    "Media Lake private UI load balancer",
                )
        s3_endpoint = ec2.InterfaceVpcEndpoint(
            self,
            "S3InterfaceEndpoint",
            vpc=vpc,
            service=ec2.InterfaceVpcEndpointAwsService.S3,
            private_dns_enabled=False,
            subnets=subnets,
            security_groups=[s3_endpoint_sg],
            open=False,
        )
        if lookup is not None:
            s3_endpoint.node.add_dependency(lookup)
        _publish(
            "PrivateUiS3EndpointIdParam",
            SSMPaths.private_ui_s3_endpoint_id(props.resource_prefix, props.environment),
            s3_endpoint.vpc_endpoint_id,
            "S3 interface endpoint the private UI load balancer forwards to",
        )
        _publish(
            "PrivateUiS3EndpointEniIdsParam",
            SSMPaths.private_ui_s3_endpoint_eni_ids(props.resource_prefix, props.environment),
            cdk.Fn.join(",", s3_endpoint.vpc_endpoint_network_interface_ids),
            "Network interface ids of the S3 interface endpoint (comma-separated)",
        )

        # The AI assistant's stream: the browser cannot reach the public AgentCore
        # data plane, so the load balancer forwards /runtimes/* to this endpoint.
        # Private DNS off: an endpoint from network.endpoints.bedrock_agentcore may
        # hold the service name in this VPC, and two cannot.
        agentcore_endpoint = ec2.InterfaceVpcEndpoint(
            self,
            "PrivateUiAgentCoreEndpoint",
            vpc=vpc,
            service=ec2.InterfaceVpcEndpointService(
                f"com.amazonaws.{self.region}.bedrock-agentcore", 443
            ),
            private_dns_enabled=False,
            subnets=subnets,
            security_groups=[endpoint_sg],
            open=False,
        )
        if lookup is not None:
            agentcore_endpoint.node.add_dependency(lookup)
        _publish(
            "PrivateUiAgentCoreEndpointIdParam",
            SSMPaths.private_ui_agentcore_endpoint_id(props.resource_prefix, props.environment),
            agentcore_endpoint.vpc_endpoint_id,
            "bedrock-agentcore interface endpoint behind the private UI's /runtimes/*",
        )
        _publish(
            "PrivateUiAgentCoreEndpointEniIdsParam",
            SSMPaths.private_ui_agentcore_endpoint_eni_ids(
                props.resource_prefix, props.environment
            ),
            cdk.Fn.join(",", agentcore_endpoint.vpc_endpoint_network_interface_ids),
            "Network interface ids of the bedrock-agentcore endpoint (comma-separated)",
        )

    def _create_extra_endpoints(
        self,
        props: CoreStackProps,
        vpc: ec2.IVpc,
        lambda_sg: ec2.ISecurityGroup,
        lookup: CustomResource | None,
    ) -> None:
        """The additional interface endpoints ``network.endpoints`` turns on.

        Off by default. Each is placed in the private subnets with private DNS, behind
        the one endpoint security group, in a created or an existing VPC.

        Two things decide where an endpoint can exist. Whether the Region offers its
        service is known at synth (``VpcEndpoints.offered``): one it does not offer is
        left out and listed in ``skipped_endpoints``. Which of the Region's
        availability zones offer it is not: zone names are per-account aliases, and in
        an existing VPC the zones are deploy-time values. So a deploy-time lookup
        returns, per endpoint, the private subnets it can be placed in.
        """
        offered, self.skipped_endpoints = VpcEndpoints.split_by_offer(
            props.extra_endpoints, self.region
        )
        if not offered:
            return
        handler_fn = self._network_lookup_function(existing_vpc=lookup is not None)
        handler_fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="DescribeEndpointServices",
                actions=["ec2:DescribeVpcEndpointServices", "ec2:DescribeSubnets"],
                # Describe* actions support no resource-level scoping.
                resources=["*"],
            )
        )
        endpoint_sg = self._endpoint_security_group(vpc, lambda_sg, lookup)
        subnet_ids = [subnet.subnet_id for subnet in vpc.private_subnets]
        # Batched by position in the table, so turning one endpoint off does not move
        # the others to a different lookup.
        order = list(VpcEndpoints.EXTRA)
        batches: dict[int, list[str]] = {}
        for key in offered:
            batches.setdefault(order.index(key) // _ENDPOINT_LOOKUP_BATCH, []).append(key)
        for number, keys in batches.items():
            placement = CustomResource(
                self,
                f"EndpointSubnets{number}",
                service_token=self._network_lookup_token(),
                resource_type="Custom::MediaLakeEndpointSubnets",
                properties={
                    "Action": "endpoint-subnets",
                    "Name": f"endpoint-subnets-{number}",
                    "SubnetIds": subnet_ids,
                    "Services": {key: VpcEndpoints.service_name(key, self.region) for key in keys},
                },
            )
            # The handler's describe grant must exist before the lookup runs.
            placement.node.add_dependency(handler_fn)
            if lookup is not None:
                placement.node.add_dependency(lookup)
            for key in keys:
                name = VpcEndpoints.attribute(key)
                ec2.CfnVPCEndpoint(
                    self,
                    f"{name}Endpoint",
                    vpc_id=vpc.vpc_id,
                    service_name=VpcEndpoints.service_name(key, self.region),
                    vpc_endpoint_type="Interface",
                    private_dns_enabled=True,
                    subnet_ids=cdk.Fn.split(",", placement.get_att_string(name)),
                    security_group_ids=[endpoint_sg.security_group_id],
                )

    def _network_lookup_function(self, *, existing_vpc: bool) -> lambda_.Function:
        """The network lookup handler and its provider, made on first use."""
        if self._network_handler is None:
            self._network_handler = self._network_function(
                "NetworkLookupFn",
                handler="handler.handler",
                timeout=Duration.minutes(5),
                description=(
                    "Checks the existing VPC Media Lake deploys into (design existing-vpc)"
                    if existing_vpc
                    else "Finds the subnets Media Lake's additional VPC endpoints can use"
                ),
            )
            self._network_provider = CustomResourceProvider(
                self,
                "NetworkLookupProvider",
                props=CustomResourceProviderProps(handler=self._network_handler),
            )
        return self._network_handler

    def _network_lookup_token(self) -> str:
        """The service token of the lookup provider (after ``_network_lookup_function``)."""
        if self._network_provider is None:
            raise RuntimeError("the network lookup function has not been created")
        return self._network_provider.service_token

    def _create_egress_probe(
        self,
        props: CoreStackProps,
        existing: ExistingNetworkProps,
        vpc: ec2.IVpc,
        lambda_sg: ec2.ISecurityGroup,
        lookup: CustomResource,
    ) -> CustomResource:
        """One probe Lambda per private subnet, run once at deploy time."""
        # Named, and granted by name pattern: an ARN reference in the handler's policy
        # would close a cycle (handler policy -> probe -> lookup -> handler).
        name_prefix = f"{props.resource_prefix}-{props.environment}-egress-probe"
        probes: list[lambda_.IFunction] = []
        for i, subnet in enumerate(vpc.private_subnets):
            probe = self._network_function(
                f"EgressProbe{i}Fn",
                function_name=f"{name_prefix}-{i + 1}",
                handler="probe.handler",
                timeout=Duration.seconds(60),
                description=f"Egress probe for private subnet {i + 1} (design existing-vpc 5.6)",
                vpc=vpc,
                vpc_subnets=ec2.SubnetSelection(subnets=[subnet]),
                security_groups=[lambda_sg],
            )
            probe.node.add_dependency(lookup)
            probes.append(probe)
        handler_fn = self._network_lookup_function(existing_vpc=True)
        handler_fn.add_to_role_policy(
            iam.PolicyStatement(
                sid="InvokeEgressProbes",
                actions=["lambda:InvokeFunction"],
                resources=[
                    f"arn:{cdk.Aws.PARTITION}:lambda:{self.region}:{self.account}:function:"
                    f"{name_prefix}-*"
                ],
            )
        )
        probe_resource = CustomResource(
            self,
            "EgressProbe",
            service_token=self._network_lookup_token(),
            resource_type="Custom::MediaLakeEgressProbe",
            properties={
                "Action": "probe",
                "VpcId": existing.vpc_id,
                "PrivateSubnetIds": existing.private_subnet_ids,
                "ProbeFunctions": [p.function_name for p in probes],
                "Hosts": [f"sts.{self.region}.amazonaws.com", "checkip.amazonaws.com"],
            },
        )
        probe_resource.node.add_dependency(lookup)
        # The handler's invoke grant must exist before the probe runs.
        probe_resource.node.add_dependency(handler_fn)
        return probe_resource

    def _network_function(
        self,
        construct_id: str,
        *,
        handler: str,
        timeout: Duration,
        description: str,
        **kwargs,
    ) -> lambda_.Function:
        log_group = logs.LogGroup(
            self,
            f"{construct_id}Logs",
            retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_INFRA_RETENTION_DAYS),
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        return lambda_.Function(
            self,
            construct_id,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler=handler,
            code=lambda_.Code.from_asset(str(repo_path(*NETWORK_LOOKUP_ENTRY))),
            timeout=timeout,
            memory_size=256,
            description=description,
            log_group=log_group,
            **kwargs,
        )

    def _s3_managed_prefix_list_id(self) -> str:
        """Deploy-time lookup of the regional S3 managed prefix list id.

        The id (``pl-...``) differs per region and is not derivable, and this repo
        avoids synth-time context lookups (``from_lookup``) so a synth needs no
        account access. ``DescribeManagedPrefixLists`` filtered on the AWS-owned
        name ``com.amazonaws.<region>.s3`` resolves it when CloudFormation runs.
        """
        prefix_list_name = f"com.amazonaws.{Stack.of(self).region}.s3"
        call = cr.AwsSdkCall(
            service="EC2",
            action="describeManagedPrefixLists",
            parameters={"Filters": [{"Name": "prefix-list-name", "Values": [prefix_list_name]}]},
            physical_resource_id=cr.PhysicalResourceId.of(prefix_list_name),
            # Narrow the response to the one field read, so a large response can
            # never exceed the custom-resource response size limit.
            output_paths=["PrefixLists.0.PrefixListId"],
        )
        lookup = cr.AwsCustomResource(
            self,
            "S3PrefixListLookup",
            on_create=call,
            on_update=call,
            policy=cr.AwsCustomResourcePolicy.from_statements(
                [
                    iam.PolicyStatement(
                        actions=["ec2:DescribeManagedPrefixLists"],
                        # Describe* actions support no resource-level scoping.
                        resources=["*"],
                    )
                ]
            ),
        )
        return lookup.get_response_field("PrefixLists.0.PrefixListId")
