"""Index Service stack for Media Lake.

Thin stack wrapper that instantiates the IndexService domain construct
and wires up shared infrastructure via SSM lookups.

Uses per-domain Lambda layer (domain-indexes) looked up from SSM for shared
domain/infra code and opensearch-py dependency.

"""

from dataclasses import dataclass

from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_events as events
from aws_cdk import aws_ssm as ssm

from constants import ContentIndex as ContentIndexConst
from constants import ResourceNames, SSMPaths
from constants import Vectors as VectorsConst
from constructs._cdk import Construct
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.compute.opensearch_client_layer import OpenSearchClientLayerConstruct
from constructs.compute.python_lambda import PythonLambdaConstruct
from constructs.core import core_vpc_subnet_attributes, import_observability
from constructs.core.role_import import import_same_account_role
from constructs.domain.index_service import IndexService, IndexServiceProps
from constructs.edge.rest_api import BaseApiGateway


@dataclass
class IndexServiceStackProps:
    """Properties for IndexServiceStack.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        resource_prefix: Resource prefix for naming (e.g., "mlake")
        event_bus_name: EventBridge bus name for cross-service events
        removal_policy: Removal policy for resources
    """

    environment: str
    resource_prefix: str
    event_bus_name: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class IndexServiceStack(Stack):
    """Index Service stack — owns /indexes API and search index workers.

    Delegates all resource creation to the ``IndexService`` domain construct.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: IndexServiceStackProps,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._props = props

        # --- SSM lookups for shared infrastructure ---
        rest_api = BaseApiGateway.import_rest_api(
            self,
            "SharedApi",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            deploy_time=True,
        )

        authorizer_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_authorizer_id(props.resource_prefix, props.environment),
        )

        config_table_name = ResourceNames.table_name(
            "config",
            props.environment,
            props.resource_prefix,
        )

        opensearch_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_endpoint(props.resource_prefix, props.environment),
        )

        # The Indexes Service owns the VECTOR plane, so it assumes the `vectors`
        # FGAC role — not the `search` one.
        #
        # This was wired to CATEGORY_SEARCH before the vector plane existed, and
        # leaving it there survives every static check: synth passes, the stack
        # deploys, and every route answers, because a route read comes from
        # DynamoDB and never touches OpenSearch. Only the vector WRITES go to the
        # cluster, and `search` holds deliberate READ-ONLY access to
        # `vec-osm-*-read` — so the first live store attempt failed with
        #
        #   AuthorizationException(403, 'security_exception', 'no permissions for
        #   [indices:data/write/delete/byquery]')
        #
        # naming the search category's role, several minutes and one paid Marengo
        # invocation into the pipeline. `vectors` is the category that carries
        # create_index/manage/write/read over `vec-osm-*`.
        vectors_role_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_category_role_arn(
                props.resource_prefix,
                props.environment,
                VectorsConst.CATEGORY_VECTORS,
            ),
        )
        self._vectors_os_role = import_same_account_role(self, "VectorsOsRole", vectors_role_arn)

        # The content-index reconciler's identity: the only FGAC role that creates, maps
        # and deletes the per-tenant family indexes.
        reconcile_role_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.opensearch_category_role_arn(
                props.resource_prefix,
                props.environment,
                ContentIndexConst.CATEGORY_INDEXES_RECONCILE,
            ),
        )
        reconcile_role = import_same_account_role(self, "ReconcileOsRole", reconcile_role_arn)
        # Imported, so it has no stage and `.url` would fail synth; the SSM endpoint
        # carries the stage and the client appends bare resource paths.
        api_gateway_endpoint = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.api_gateway_rest_api_endpoint(props.resource_prefix, props.environment),
        )
        observability = import_observability(
            self,
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        s3v_bucket_name = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.s3_vector_bucket_name(props.resource_prefix, props.environment),
        )
        s3v_bucket_arn = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.s3_vector_bucket_arn(props.resource_prefix, props.environment),
        )

        # VPC + Lambda SG
        vpc_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.core_vpc_id(props.resource_prefix, props.environment),
        )
        lambda_sg_id = ssm.StringParameter.value_for_string_parameter(
            self,
            SSMPaths.core_lambda_sg_id(props.resource_prefix, props.environment),
        )
        # One shared helper pairs each private subnet with the AZ it is
        # actually in, and uses all of them -- see constructs/core/vpc_import.py.
        _core_subnets = core_vpc_subnet_attributes(
            self, resource_prefix=props.resource_prefix, environment=props.environment
        )
        vpc = ec2.Vpc.from_vpc_attributes(
            self,
            "Vpc",
            vpc_id=vpc_id,
            **_core_subnets,
        )
        lambda_sg = ec2.SecurityGroup.from_security_group_id(self, "LambdaSg", lambda_sg_id)

        indexes_domain_layer = PythonLambdaConstruct.lookup_domain_layer(
            self,
            domain_name="indexes",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
        )

        opensearch_layer = OpenSearchClientLayerConstruct.from_ssm_lookup(
            self,
            "OsClientLayer",
            environment=props.environment,
            resource_prefix=props.resource_prefix,
        )

        factory = LambdaFactory(
            self,
            "LambdaFactory",
            props=LambdaFactoryProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                event_bus_name=props.event_bus_name,
                vpc=vpc,
                lambda_sg=lambda_sg,
            ),
        )

        event_bus = events.EventBus.from_event_bus_name(
            self,
            "AppBus",
            props.event_bus_name,
        )

        # --- Domain construct ---
        self._service = IndexService(
            self,
            "IndexService",
            props=IndexServiceProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                config_table_name=config_table_name,
                opensearch_endpoint=opensearch_endpoint,
                s3_vector_bucket_name=s3v_bucket_name,
                s3_vector_bucket_arn=s3v_bucket_arn,
                rest_api=rest_api,
                authorizer_id=authorizer_id,
                factory=factory,
                indexes_domain_layer=indexes_domain_layer,
                opensearch_layer=opensearch_layer,
                opensearch_role=self._vectors_os_role,
                event_bus=event_bus,
                reconcile_role=reconcile_role,
                observability=observability,
                api_gateway_endpoint=api_gateway_endpoint,
                removal_policy=props.removal_policy,
            ),
        )

        # Trigger API Gateway deployment
        from constructs.edge.api_deployment import ApiDeploymentTrigger

        ApiDeploymentTrigger(
            self,
            "ApiDeployment",
            resource_prefix=props.resource_prefix,
            environment=props.environment,
            stack_label="IndexServiceStack",
            depends_on=[self._service.api_fn],
        )

        CfnOutput(
            self,
            "IndexesApiFunctionArn",
            value=self._service.api_fn.function.function_arn,
            description="Index Service API Lambda function ARN",
        )
