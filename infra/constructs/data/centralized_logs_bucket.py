"""Centralized logs bucket construct for Media Lake.

This construct creates a single S3 bucket for all logs across the application:
- CloudFront access logs
- S3 access logs
- Bedrock invocation logs
- API Gateway logs
- Lambda logs (exported from CloudWatch)
- WAF logs
- ALB access logs
- VPC Flow logs

Includes lifecycle policies to optimize storage costs:
- Transition to Infrequent Access after configurable period
- Transition to Glacier after configurable period
- Optional expiration after configurable period
"""

from dataclasses import dataclass

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import S3, LifecycleConfig, ResourceNames, SSMPaths

from .._cdk import Construct


@dataclass
class CentralizedLogsBucketProps:
    """Properties for CentralizedLogsBucket construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        removal_policy: Removal policy for the bucket (default: DESTROY)
        auto_delete_objects: Auto-delete objects on stack deletion (default: True)
        infrequent_access_months: Months until transition to IA (default: 1)
        glacier_months: Months until transition to Glacier (default: 6)
        expiration_months: Months until deletion (default: None - no expiration)
        enable_expiration: Whether to enable object expiration (default: False)
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    auto_delete_objects: bool = True
    infrequent_access_months: int = LifecycleConfig.DEFAULT_INFREQUENT_ACCESS_MONTHS
    glacier_months: int = LifecycleConfig.DEFAULT_GLACIER_MONTHS
    expiration_months: int | None = None
    enable_expiration: bool = False


class CentralizedLogsBucket(Construct):
    """Centralized S3 bucket for all Media Lake logs.

    This construct creates a secure S3 bucket with:
    - S3-managed encryption (required for CloudFront logging)
    - Block all public access
    - Enforce SSL/TLS
    - ACLs enabled for CloudFront logging
    - Lifecycle policies for cost optimization
    - Proper permissions for various AWS services to write logs
    - SSM parameters for cross-stack references
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: CentralizedLogsBucketProps,
    ) -> None:
        super().__init__(scope, construct_id)

        stack = Stack.of(self)

        # Validate lifecycle configuration
        LifecycleConfig.validate_months(props.infrequent_access_months, "infrequent_access_months")
        LifecycleConfig.validate_months(props.glacier_months, "glacier_months")

        if props.enable_expiration and props.expiration_months:
            LifecycleConfig.validate_months(props.expiration_months, "expiration_months")

            # Ensure expiration is after glacier transition
            if props.expiration_months <= props.glacier_months:
                raise ValueError(
                    f"expiration_months ({props.expiration_months}) must be greater than "
                    f"glacier_months ({props.glacier_months})"
                )

        # Ensure glacier is after IA transition
        if props.glacier_months <= props.infrequent_access_months:
            raise ValueError(
                f"glacier_months ({props.glacier_months}) must be greater than "
                f"infrequent_access_months ({props.infrequent_access_months})"
            )

        # Note: Using S3-managed encryption for logs bucket as some services
        # (like CloudFront) have limitations with KMS-encrypted log buckets
        self._kms_key = None

        # Build lifecycle rules
        lifecycle_rules = self._build_lifecycle_rules(props)

        # Create the bucket
        # CloudFront logging requires ACLs to be enabled
        self._bucket = s3.Bucket(
            self,
            "Bucket",
            bucket_name=ResourceNames.bucket_name(
                "logs",
                props.environment,
                props.resource_prefix,
                account_id=stack.account,
                region=stack.region,
            ),
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            versioned=False,  # Logs don't need versioning
            removal_policy=props.removal_policy,
            auto_delete_objects=props.auto_delete_objects,
            encryption=s3.BucketEncryption.S3_MANAGED,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_PREFERRED,
            lifecycle_rules=lifecycle_rules,
        )

        # Add bucket policy for various AWS services to write logs
        self._add_service_permissions(stack)

        # Store environment and prefix for SSM paths
        self._environment = props.environment
        self._resource_prefix = props.resource_prefix

        # Create SSM parameters for cross-stack references
        self._create_ssm_parameters(props.resource_prefix, props.environment)

    def _build_lifecycle_rules(self, props: CentralizedLogsBucketProps) -> list[s3.LifecycleRule]:
        """Build lifecycle rules for the logs bucket."""

        ia_days = LifecycleConfig.months_to_days(props.infrequent_access_months)
        glacier_days = LifecycleConfig.months_to_days(props.glacier_months)

        transitions = [
            s3.Transition(
                storage_class=s3.StorageClass.INFREQUENT_ACCESS,
                transition_after=Duration.days(ia_days),
            ),
            s3.Transition(
                storage_class=s3.StorageClass.GLACIER,
                transition_after=Duration.days(glacier_days),
            ),
        ]

        if props.enable_expiration and props.expiration_months:
            expiration_days = LifecycleConfig.months_to_days(props.expiration_months)
            return [
                s3.LifecycleRule(
                    id="LogsLifecycleRule",
                    enabled=True,
                    transitions=transitions,
                    expiration=Duration.days(expiration_days),
                )
            ]

        return [
            s3.LifecycleRule(
                id="LogsLifecycleRule",
                enabled=True,
                transitions=transitions,
            )
        ]

    def _add_service_permissions(self, stack: Stack) -> None:
        """Add bucket policy permissions for AWS services to write logs."""

        # Bedrock invocation logs
        self._bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="AllowBedrockLogs",
                effect=iam.Effect.ALLOW,
                principals=[iam.ServicePrincipal("bedrock.amazonaws.com")],
                actions=["s3:PutObject"],
                resources=[f"{self._bucket.bucket_arn}/{S3.LogPrefixes.BEDROCK}*"],
                conditions={"StringEquals": {"aws:SourceAccount": stack.account}},
            )
        )

        # VPC Flow Logs
        self._bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="AllowVPCFlowLogs",
                effect=iam.Effect.ALLOW,
                principals=[iam.ServicePrincipal("delivery.logs.amazonaws.com")],
                actions=["s3:PutObject"],
                resources=[f"{self._bucket.bucket_arn}/{S3.LogPrefixes.VPC_FLOW}*"],
                conditions={
                    "StringEquals": {
                        "s3:x-amz-acl": "bucket-owner-full-control",
                        "aws:SourceAccount": stack.account,
                    },
                },
            )
        )

        # Allow delivery.logs.amazonaws.com to check bucket ACL
        self._bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="AllowLogDeliveryAclCheck",
                effect=iam.Effect.ALLOW,
                principals=[iam.ServicePrincipal("delivery.logs.amazonaws.com")],
                actions=["s3:GetBucketAcl"],
                resources=[self._bucket.bucket_arn],
                conditions={"StringEquals": {"aws:SourceAccount": stack.account}},
            )
        )

        # ALB access logs
        self._bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="AllowALBLogs",
                effect=iam.Effect.ALLOW,
                principals=[iam.ServicePrincipal("elasticloadbalancing.amazonaws.com")],
                actions=["s3:PutObject"],
                resources=[f"{self._bucket.bucket_arn}/{S3.LogPrefixes.ALB}*"],
            )
        )

    def _create_ssm_parameters(self, resource_prefix: str, environment: str) -> None:
        """Create SSM parameters for cross-stack references."""
        ssm.StringParameter(
            self,
            "BucketNameParameter",
            parameter_name=SSMPaths.logs_bucket_name(resource_prefix, environment),
            string_value=self._bucket.bucket_name,
            description="Centralized logs bucket name",
        )

        ssm.StringParameter(
            self,
            "BucketArnParameter",
            parameter_name=SSMPaths.logs_bucket_arn(resource_prefix, environment),
            string_value=self._bucket.bucket_arn,
            description="Centralized logs bucket ARN",
        )

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        environment: str,
        resource_prefix: str,
    ) -> s3.IBucket:
        """Look up the centralized logs bucket using deterministic naming.

        This method allows other stacks to reference the logs bucket without
        creating a direct dependency on the logs bucket stack.

        Args:
            scope: CDK construct scope
            construct_id: Unique identifier for the imported bucket
            resource_prefix: Resource prefix (e.g., "ml2")
            environment: Deployment environment (dev, staging, prod)
            resource_prefix: Resource prefix from config (e.g., "mlake")

        Returns:
            The imported S3 bucket interface
        """
        # Bucket name follows: {resource_prefix}-{environment}-logs-{account7}-{region}
        stack = Stack.of(scope)
        bucket_name = ResourceNames.bucket_name(
            "logs",
            environment,
            resource_prefix,
            account_id=stack.account,
            region=stack.region,
        )

        return s3.Bucket.from_bucket_name(scope, construct_id, bucket_name)

    @property
    def bucket(self) -> s3.IBucket:
        """Returns the S3 bucket interface."""
        return self._bucket

    @property
    def bucket_arn(self) -> str:
        """Returns the bucket ARN."""
        return self._bucket.bucket_arn

    @property
    def bucket_name(self) -> str:
        """Returns the bucket name."""
        return self._bucket.bucket_name

    @property
    def kms_key(self) -> kms.IKey | None:
        """Returns the KMS key used for encryption, if any."""
        return self._kms_key

    def get_prefix(self, log_type: str) -> str:
        """Get the standard prefix for a log type.

        Args:
            log_type: One of 'cloudfront', 's3', 'bedrock', 'api-gateway',
                     'lambda', 'waf', 'alb', 'vpc-flow'

        Returns:
            The standard prefix for the log type
        """
        prefix_map = {
            "cloudfront": S3.LogPrefixes.CLOUDFRONT,
            "s3": S3.LogPrefixes.S3_ACCESS,
            "bedrock": S3.LogPrefixes.BEDROCK,
            "api-gateway": S3.LogPrefixes.API_GATEWAY,
            "lambda": S3.LogPrefixes.LAMBDA,
            "waf": S3.LogPrefixes.WAF,
            "alb": S3.LogPrefixes.ALB,
            "vpc-flow": S3.LogPrefixes.VPC_FLOW,
        }
        return prefix_map.get(log_type, f"{log_type}/")
