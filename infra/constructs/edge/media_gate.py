"""The media gate: the Lambda behind ``/media/*`` on the private UI's load balancer.

In public mode CloudFront serves ``/media/*`` from the Derived and Display buckets and
checks the ``CloudFront-*`` signed cookies the media service mints. With
``network.private_deployment`` there is no distribution, so this function does that check and
returns the object (``backend/src/media/workers/media_gate``).

Least privilege: read objects in the two buckets, read the key-pair id parameter, and
read the CloudFront public key. It never reads the private signing key.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3

from constants import CloudWatch, SSMPaths
from constants import Lambda as LambdaConstants

from .._cdk import Construct
from ..compute.python_lambda import PythonLambdaConstruct

_HANDLER_DIR = (
    Path(__file__).parent.parent.parent.parent
    / "backend"
    / "src"
    / "media"
    / "workers"
    / "media_gate"
)


@dataclass(frozen=True)
class MediaGateProps:
    """Properties for :class:`MediaGate`."""

    environment: str
    resource_prefix: str
    #: The private site's host name: the domain the media cookies are minted for.
    site_domain: str
    derived_bucket: s3.IBucket
    display_bucket: s3.IBucket


class MediaGate(Construct):
    """One Lambda function, with its log group and its read-only rights."""

    def __init__(self, scope: Construct, construct_id: str, *, props: MediaGateProps) -> None:
        super().__init__(scope, construct_id)
        prefix, env = props.resource_prefix, props.environment
        region = Stack.of(self).region
        fn_name = f"{prefix}-{env}-media-gate"
        key_param = SSMPaths.media_signing_key_pair_id(prefix, env)

        log_group = logs.LogGroup(
            self,
            "LogGroup",
            log_group_name=f"/aws/lambda/{fn_name}",
            retention=CloudWatch.days_to_retention(CloudWatch.DEFAULT_RETENTION_DAYS),
            removal_policy=RemovalPolicy.DESTROY,
        )
        self.function = lambda_.Function(
            self,
            "Function",
            function_name=fn_name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="media_gate_handler.handler",
            code=lambda_.Code.from_asset(str(_HANDLER_DIR)),
            layers=[
                # ``domain.media_gate`` and ``cryptography`` ship in the media domain layer.
                PythonLambdaConstruct.lookup_domain_layer(
                    self, domain_name="media", resource_prefix=prefix, environment=env
                ),
                lambda_.LayerVersion.from_layer_version_arn(
                    self, "PowertoolsLayer", LambdaConstants.powertools_layer_arn(region, "arm64")
                ),
            ],
            # A 700 KB chunk read from S3 and base64-encoded is quick; the memory buys
            # network and CPU for the RSA check.
            memory_size=512,
            timeout=Duration.seconds(15),
            description="Checks the media cookie and serves /media/* behind the private UI load balancer.",
            log_group=log_group,
            environment={
                "SITE_DOMAIN": props.site_domain,
                "KEY_PAIR_ID_SSM_PARAM": key_param,
                "DERIVED_BUCKET": props.derived_bucket.bucket_name,
                "DISPLAY_BUCKET": props.display_bucket.bucket_name,
                "POWERTOOLS_SERVICE_NAME": "media-gate",
            },
        )
        role = self.function.role
        assert role is not None  # noqa: S101 - lambda_.Function always makes one
        role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["s3:GetObject"],
                resources=[
                    props.derived_bucket.arn_for_objects("tenant/*"),
                    props.display_bucket.arn_for_objects("tenant/*"),
                ],
            )
        )
        role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter"],
                resources=[
                    Stack.of(self).format_arn(
                        service="ssm", resource="parameter", resource_name=key_param.lstrip("/")
                    )
                ],
            )
        )
        role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["cloudfront:GetPublicKey"],
                # CloudFront public-key APIs are not resource-scoped (as in MediaDelivery).
                resources=["*"],
            )
        )
