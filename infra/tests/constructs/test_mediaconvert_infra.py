"""CDK template assertion tests for the MediaConvert Infrastructure construct.

Tests that the MediaConvertInfra construct correctly:
- Creates IAM execution role with trust policy for mediaconvert.amazonaws.com
- Owns no S3 bucket (outputs go to the pipeline data bucket)
- Creates SSM parameters for endpoint URL, execution role ARN and queue ARN
- Creates AwsCustomResource for MediaConvert endpoint discovery (DescribeEndpoints)
- Grants KMS permissions (Decrypt, GenerateDataKey) on the execution role


"""

import json

import pytest
from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk.assertions import Match, Template

from constructs.domain.mediaconvert_infra import MediaConvertInfra, MediaConvertInfraProps


def _create_template(
    environment: str = "dev",
    resource_prefix: str = "mlake",
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY,
    account: str = "123456789012",
    region: str = "us-east-1",
    reframe_enabled: bool = True,
) -> Template:
    """Helper to create a Template from a stack containing MediaConvertInfra."""
    app = App()
    env = Environment(account=account, region=region)
    stack = Stack(app, "TestStack", env=env)

    MediaConvertInfra(
        stack,
        "MediaConvertInfra",
        props=MediaConvertInfraProps(
            environment=environment,
            resource_prefix=resource_prefix,
            removal_policy=removal_policy,
            reframe_enabled=reframe_enabled,
        ),
    )

    return Template.from_stack(stack)


@pytest.fixture
def template():
    return _create_template()


# ===========================================================================
# IAM Execution Role Tests
# ===========================================================================


class TestExecutionRole:
    """Tests for the MediaConvert execution role."""

    def test_execution_role_has_mediaconvert_trust_policy(self, template):
        """Execution role trusts mediaconvert.amazonaws.com service principal."""
        template.has_resource_properties(
            "AWS::IAM::Role",
            {
                "AssumeRolePolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": "sts:AssumeRole",
                                    "Effect": "Allow",
                                    "Principal": {
                                        "Service": "mediaconvert.amazonaws.com",
                                    },
                                }
                            ),
                        ]
                    ),
                },
            },
        )

    def test_execution_role_has_kms_permissions(self, template):
        """Execution role has KMS Decrypt and GenerateDataKey permissions."""
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": Match.array_with(
                                        [
                                            "kms:Decrypt",
                                            "kms:GenerateDataKey",
                                        ]
                                    ),
                                    "Effect": "Allow",
                                }
                            ),
                        ]
                    ),
                },
            },
        )

    def test_execution_role_has_s3_read_permissions(self, template):
        """Execution role has S3 read permissions on source buckets."""
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": Match.array_with(
                                        [
                                            "s3:GetObject",
                                            "s3:GetObjectVersion",
                                            "s3:GetBucketLocation",
                                            "s3:ListBucket",
                                        ]
                                    ),
                                    "Effect": "Allow",
                                }
                            ),
                        ]
                    ),
                },
            },
        )


# ===========================================================================
# No bucket
# ===========================================================================


class TestNoBucket:
    """MediaConvert writes to the pipeline data bucket, so the construct owns no bucket."""

    def test_no_bucket_is_created(self, template):
        template.resource_count_is("AWS::S3::Bucket", 0)

    def test_no_output_bucket_parameter(self, template):
        names = [
            r["Properties"]["Name"]
            for r in template.to_json()["Resources"].values()
            if r["Type"] == "AWS::SSM::Parameter"
        ]
        assert not [n for n in names if "bucket" in n], names


# ===========================================================================
# SSM Parameters Tests
# ===========================================================================


class TestSSMParameters:
    """Tests for SSM parameters published by MediaConvert infrastructure."""

    def test_endpoint_url_ssm_parameter(self, template):
        """SSM parameter exists for MediaConvert endpoint URL."""
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/mlake/dev/mediaconvert/endpoint-url",
                "Type": "String",
            },
        )

    def test_execution_role_arn_ssm_parameter(self, template):
        """SSM parameter exists for MediaConvert execution role ARN."""
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/mlake/dev/mediaconvert/execution-role-arn",
                "Type": "String",
            },
        )

    def test_three_ssm_parameters_created(self, template):
        """Role ARN, endpoint URL and (2.4.0) the pipeline queue ARN."""
        template.resource_count_is("AWS::SSM::Parameter", 3)


# ===========================================================================
# Custom Resource (Endpoint Discovery) Tests
# ===========================================================================


class TestEndpointDiscovery:
    """Tests for the MediaConvert endpoint discovery CustomResource."""

    def test_custom_resource_exists(self, template):
        """Custom resource for MediaConvert endpoint discovery exists."""
        template.has_resource_properties(
            "Custom::MediaConvertEndpoint",
            Match.any_value(),
        )

    def test_custom_resource_has_describe_endpoints_policy(self, template):
        """Custom resource Lambda has mediaconvert:DescribeEndpoints permission."""
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": "mediaconvert:DescribeEndpoints",
                                    "Effect": "Allow",
                                    "Resource": "*",
                                }
                            ),
                        ]
                    ),
                },
            },
        )


# ===========================================================================
# Naming Convention Tests (different accounts/regions)
# ===========================================================================


class TestNamingConventions:
    """Tests for SSM naming across environments."""

    def test_ssm_paths_with_different_environment(self):
        """SSM paths use the correct environment."""
        template = _create_template(environment="staging", resource_prefix="ml2")
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/ml2/staging/mediaconvert/endpoint-url",
                "Type": "String",
            },
        )
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/ml2/staging/mediaconvert/execution-role-arn",
                "Type": "String",
            },
        )


class TestSocialReframingPrerequisites:
    """mediaconvert-submit 2.4.0: smart crop needs Inference IAM and a feed budget."""

    def test_execution_role_can_run_elemental_inference_feeds(self, template):
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Sid": "ElementalInferenceSmartFeatures",
                                    "Effect": "Allow",
                                    "Action": Match.array_with(
                                        [
                                            "elemental-inference:CreateFeed",
                                            "elemental-inference:PutMedia",
                                            "elemental-inference:GetMetadata",
                                            "elemental-inference:DeleteFeed",
                                        ]
                                    ),
                                    "Resource": "*",
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_pipeline_queue_allows_concurrent_feeds(self, template):
        """A queue whose feed limit is 0 refuses every Smart-feature job."""
        template.resource_count_is("AWS::MediaConvert::Queue", 1)
        template.has_resource_properties(
            "AWS::MediaConvert::Queue",
            {
                "Name": "mlake-dev-pipelines",
                "PricingPlan": "ON_DEMAND",
                "MaximumConcurrentFeeds": 2,
            },
        )

    def test_queue_arn_is_published_to_ssm(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/mlake/dev/mediaconvert/queue-arn",
                "Type": "String",
                "Value": {"Fn::GetAtt": [Match.string_like_regexp("PipelineQueue"), "Arn"]},
            },
        )

    def test_feed_budget_is_configurable(self):
        app = App()
        stack = Stack(app, "Feeds", env=Environment(account="123456789012", region="us-east-1"))
        MediaConvertInfra(
            stack,
            "MC",
            props=MediaConvertInfraProps(
                environment="dev", resource_prefix="mlake", max_concurrent_feeds=4
            ),
        )
        Template.from_stack(stack).has_resource_properties(
            "AWS::MediaConvert::Queue", {"MaximumConcurrentFeeds": 4}
        )


# ===========================================================================
# reframe.enabled: false — no queue, no Elemental Inference
# ===========================================================================


class TestReframeDisabled:
    """With reframing off the construct calls neither CreateQueue nor Inference."""

    @pytest.fixture(scope="class")
    def off(self) -> Template:
        return _create_template(reframe_enabled=False)

    def test_creates_no_queue(self, off: Template) -> None:
        off.resource_count_is("AWS::MediaConvert::Queue", 0)

    def test_jobs_go_to_the_default_queue(self, off: Template) -> None:
        params = off.find_resources(
            "AWS::SSM::Parameter",
            {"Properties": {"Description": "MediaConvert queue ARN for pipeline transcoding jobs"}},
        )
        assert len(params) == 1
        value = json.dumps(next(iter(params.values()))["Properties"]["Value"])
        assert "mediaconvert:us-east-1:123456789012:queues/Default" in value

    def test_role_gets_no_elemental_inference(self, off: Template) -> None:
        for policy in off.find_resources("AWS::IAM::Policy").values():
            assert "elemental-inference:" not in json.dumps(policy["Properties"]["PolicyDocument"])

    def test_default_keeps_the_queue_and_inference(self, template: Template) -> None:
        template.resource_count_is("AWS::MediaConvert::Queue", 1)
        policies = json.dumps(template.find_resources("AWS::IAM::Policy"))
        assert "elemental-inference:CreateFeed" in policies
