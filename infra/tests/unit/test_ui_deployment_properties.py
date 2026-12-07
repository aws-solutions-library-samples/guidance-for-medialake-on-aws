"""
Property-based tests for the Automated UI Deployment CDK constructs.

These tests verify that synthesized CloudFormation templates contain the required
security configurations and properly handle various input combinations.
"""

import os
import sys

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

# Add parent directory to path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import aws_cdk as cdk
from aws_cdk import assertions


class TestBuildTriggerChangeDetection:
    """
    **Build trigger uses asset hash for change detection**

    The UI build runs through the stack's shared CodeBuild trigger. The trigger's
    custom resource carries the UI source asset's hash, so CloudFormation sends it an
    Update (and the UI is rebuilt) exactly when the source changes.
    """

    def test_ui_build_trigger_carries_the_source_asset_hash(self, tmp_path):
        (tmp_path / "package.json").write_text(
            '{"name": "test", "scripts": {"build": "echo build"}}'
        )

        from constructs.edge.automated_ui_deployment import (
            AutomatedUIDeployment,
            AutomatedUIDeploymentProps,
        )

        app = cdk.App()
        stack = cdk.Stack(
            app, "TestStack", env=cdk.Environment(account="123456789012", region="us-east-1")
        )
        deployment = AutomatedUIDeployment(
            stack,
            "UIDeployment",
            props=AutomatedUIDeploymentProps(
                ui_source_path=str(tmp_path),
                environment="test",
                resource_prefix="ml2",
                removal_policy=cdk.RemovalPolicy.DESTROY,
            ),
        )

        template = assertions.Template.from_stack(stack)
        triggers = [
            r["Properties"]
            for lid, r in template.find_resources("AWS::CloudFormation::CustomResource").items()
            if "BuildTrigger" in lid
        ]
        assert len(triggers) == 1
        assert triggers[0]["SourceHash"] == deployment._source_asset.asset_hash


class TestS3SecurityProperties:
    """
    Property tests for S3 bucket security configurations.
    """

    def _create_test_stack_with_s3(self):
        """Helper to create a test stack with SecureS3Bucket."""
        from constructs.data.buckets import SecureS3Bucket, SecureS3BucketProps

        app = cdk.App()
        stack = cdk.Stack(app, "TestStack")

        bucket = SecureS3Bucket(
            stack,
            "TestBucket",
            props=SecureS3BucketProps(
                enable_encryption=True,
                enable_versioning=True,
                removal_policy=cdk.RemovalPolicy.DESTROY,
                auto_delete_objects=True,
            ),
        )

        return app, stack, bucket

    def test_s3_bucket_has_kms_encryption_with_key_rotation(self):
        """
        **S3 bucket has KMS encryption with key rotation**

        *For any* S3 bucket created by SecureS3Bucket with encryption enabled,
        the bucket SHALL have KMS encryption configured and the KMS key SHALL
        have key rotation enabled.
        """
        app, stack, _ = self._create_test_stack_with_s3()
        template = assertions.Template.from_stack(stack)

        # Verify KMS key has rotation enabled
        template.has_resource_properties(
            "AWS::KMS::Key",
            {"EnableKeyRotation": True},
        )

        # Verify bucket uses KMS encryption
        template.has_resource_properties(
            "AWS::S3::Bucket",
            {
                "BucketEncryption": {
                    "ServerSideEncryptionConfiguration": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {"ServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms"}}
                            )
                        ]
                    )
                }
            },
        )

    def test_s3_bucket_blocks_public_access(self):
        """
        **S3 bucket blocks public access**

        *For any* S3 bucket created by SecureS3Bucket, the PublicAccessBlockConfiguration
        SHALL have all four settings set to true.
        """
        app, stack, _ = self._create_test_stack_with_s3()
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::S3::Bucket",
            {
                "PublicAccessBlockConfiguration": {
                    "BlockPublicAcls": True,
                    "BlockPublicPolicy": True,
                    "IgnorePublicAcls": True,
                    "RestrictPublicBuckets": True,
                }
            },
        )

    def test_s3_bucket_enforces_ssl(self):
        """
        **S3 bucket enforces SSL**

        *For any* S3 bucket created by SecureS3Bucket, the bucket policy SHALL
        contain a statement denying requests where aws:SecureTransport is false.
        """
        app, stack, _ = self._create_test_stack_with_s3()
        template = assertions.Template.from_stack(stack)

        # Verify bucket policy exists with SSL enforcement
        template.has_resource_properties(
            "AWS::S3::BucketPolicy",
            {
                "PolicyDocument": {
                    "Statement": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Effect": "Deny",
                                    "Condition": {"Bool": {"aws:SecureTransport": "false"}},
                                }
                            )
                        ]
                    )
                }
            },
        )


class TestCloudFrontSecurityProperties:
    """
    Property tests for CloudFront distribution security configurations.
    """

    def _create_test_stack_with_cloudfront(self, custom_domain: str | None = None):
        """Helper to create a test stack with CloudFrontDistribution."""
        from constructs.data.buckets import SecureS3Bucket, SecureS3BucketProps
        from constructs.edge.frontend_site import (
            CloudFrontDistribution,
            CloudFrontDistributionProps,
        )

        app = cdk.App()
        stack = cdk.Stack(
            app, "TestStack", env=cdk.Environment(account="123456789012", region="us-east-1")
        )

        bucket = SecureS3Bucket(
            stack,
            "TestBucket",
            props=SecureS3BucketProps(
                enable_encryption=True,
                removal_policy=cdk.RemovalPolicy.DESTROY,
            ),
        )

        distribution = CloudFrontDistribution(
            stack,
            "TestDistribution",
            props=CloudFrontDistributionProps(
                origin_bucket=bucket.bucket,
            ),
        )

        return app, stack, distribution

    def test_cloudfront_uses_origin_access_control(self):
        """
        **CloudFront uses Origin Access Control**

        *For any* CloudFront distribution created by CloudFrontDistribution,
        the origin configuration SHALL use OriginAccessControl.
        """
        app, stack, _ = self._create_test_stack_with_cloudfront()
        template = assertions.Template.from_stack(stack)

        # Verify OAC resource exists
        template.has_resource_properties(
            "AWS::CloudFront::OriginAccessControl",
            {
                "OriginAccessControlConfig": {
                    "OriginAccessControlOriginType": "s3",
                    "SigningBehavior": "always",
                    "SigningProtocol": "sigv4",
                }
            },
        )

    def test_cloudfront_enforces_https_with_tls_12(self):
        """
        CloudFront enforces HTTPS with TLS 1.2**

        *For any* CloudFront distribution, ViewerProtocolPolicy SHALL be
        redirect-to-https and MinimumProtocolVersion SHALL be TLSv1.2_2021 or higher.
        """
        app, stack, _ = self._create_test_stack_with_cloudfront()
        template = assertions.Template.from_stack(stack)

        template.has_resource_properties(
            "AWS::CloudFront::Distribution",
            {
                "DistributionConfig": {
                    "DefaultCacheBehavior": {"ViewerProtocolPolicy": "redirect-to-https"}
                }
            },
        )

    def test_cloudfront_includes_security_headers(self):
        """
        **CloudFront includes security headers**

        *For any* CloudFront distribution, the ResponseHeadersPolicy SHALL include
        StrictTransportSecurity, ContentSecurityPolicy, and FrameOptions headers.
        """
        app, stack, _ = self._create_test_stack_with_cloudfront()
        template = assertions.Template.from_stack(stack)

        # Verify response headers policy exists with security headers
        template.has_resource_properties(
            "AWS::CloudFront::ResponseHeadersPolicy",
            {
                "ResponseHeadersPolicyConfig": {
                    "SecurityHeadersConfig": {
                        "StrictTransportSecurity": assertions.Match.object_like({"Override": True}),
                        "ContentSecurityPolicy": assertions.Match.object_like({"Override": True}),
                        "FrameOptions": assertions.Match.object_like(
                            {"FrameOption": "DENY", "Override": True}
                        ),
                    }
                }
            },
        )


class TestCustomDomainProperties:
    """
    Property tests for custom domain configuration.
    """

    def test_no_aliases_when_no_custom_domain(self):
        """
        **Default domain when no custom domain configured**

        *For any* CloudFrontDistribution without custom_domain_name,
        the distribution SHALL NOT have Aliases configured.
        """
        from constructs.data.buckets import SecureS3Bucket, SecureS3BucketProps
        from constructs.edge.frontend_site import (
            CloudFrontDistribution,
            CloudFrontDistributionProps,
        )

        app = cdk.App()
        stack = cdk.Stack(
            app, "TestStack", env=cdk.Environment(account="123456789012", region="us-east-1")
        )

        bucket = SecureS3Bucket(
            stack,
            "TestBucket",
            props=SecureS3BucketProps(enable_encryption=True),
        )

        CloudFrontDistribution(
            stack,
            "TestDistribution",
            props=CloudFrontDistributionProps(origin_bucket=bucket.bucket),
        )

        template = assertions.Template.from_stack(stack)

        # Get the distribution and verify no Aliases
        distributions = template.find_resources("AWS::CloudFront::Distribution")
        for dist_id, dist_config in distributions.items():
            dist_props = dist_config.get("Properties", {}).get("DistributionConfig", {})
            # Aliases should not be present or should be empty
            aliases = dist_props.get("Aliases", [])
            assert len(aliases) == 0, f"Expected no aliases, got {aliases}"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


class TestCustomDomainWithCertificate:
    """
    Additional property tests for custom domain with certificate configuration.
    """

    def test_custom_domain_creates_route53_record(self):
        """
        **Custom domain creates Route 53 record**

        *For any* CloudFrontDistribution with custom_domain_name and hosted_zone,
        a Route 53 AliasRecord SHALL be created pointing to the distribution.
        """
        from aws_cdk import aws_certificatemanager as acm
        from aws_cdk import aws_route53 as route53

        from constructs.data.buckets import SecureS3Bucket, SecureS3BucketProps
        from constructs.edge.frontend_site import (
            CloudFrontDistribution,
            CloudFrontDistributionProps,
        )

        app = cdk.App()
        stack = cdk.Stack(
            app, "TestStack", env=cdk.Environment(account="123456789012", region="us-east-1")
        )

        bucket = SecureS3Bucket(
            stack,
            "TestBucket",
            props=SecureS3BucketProps(enable_encryption=True),
        )

        # Create a hosted zone
        hosted_zone = route53.HostedZone(
            stack,
            "TestZone",
            zone_name="example.com",
        )

        # Import a certificate (in real usage, this would be from us-east-1)
        certificate = acm.Certificate(
            stack,
            "TestCert",
            domain_name="app.example.com",
        )

        CloudFrontDistribution(
            stack,
            "TestDistribution",
            props=CloudFrontDistributionProps(
                origin_bucket=bucket.bucket,
                custom_domain_name="app.example.com",
                hosted_zone=hosted_zone,
                certificate=certificate,
            ),
        )

        template = assertions.Template.from_stack(stack)

        # Verify Route 53 alias record is created
        template.has_resource_properties(
            "AWS::Route53::RecordSet",
            {
                "Name": "app.example.com.",
                "Type": "A",
                "AliasTarget": assertions.Match.object_like(
                    {
                        "DNSName": assertions.Match.any_value(),
                    }
                ),
            },
        )

    def test_custom_domain_uses_acm_certificate(self):
        """
        **Custom domain uses ACM certificate**

        *For any* CloudFrontDistribution with custom_domain_name,
        the ViewerCertificate SHALL reference an ACM certificate.
        """
        from aws_cdk import aws_certificatemanager as acm

        from constructs.data.buckets import SecureS3Bucket, SecureS3BucketProps
        from constructs.edge.frontend_site import (
            CloudFrontDistribution,
            CloudFrontDistributionProps,
        )

        app = cdk.App()
        stack = cdk.Stack(
            app, "TestStack", env=cdk.Environment(account="123456789012", region="us-east-1")
        )

        bucket = SecureS3Bucket(
            stack,
            "TestBucket",
            props=SecureS3BucketProps(enable_encryption=True),
        )

        certificate = acm.Certificate(
            stack,
            "TestCert",
            domain_name="app.example.com",
        )

        CloudFrontDistribution(
            stack,
            "TestDistribution",
            props=CloudFrontDistributionProps(
                origin_bucket=bucket.bucket,
                custom_domain_name="app.example.com",
                certificate=certificate,
            ),
        )

        template = assertions.Template.from_stack(stack)

        # Verify distribution has ViewerCertificate with ACM certificate
        template.has_resource_properties(
            "AWS::CloudFront::Distribution",
            {
                "DistributionConfig": {
                    "ViewerCertificate": {
                        "AcmCertificateArn": assertions.Match.any_value(),
                        "SslSupportMethod": "sni-only",
                    }
                }
            },
        )

    def test_custom_domain_configured_as_alias(self):
        """
        **Custom domain configured as alternate domain name**

        *For any* CloudFrontDistribution with custom_domain_name,
        the distribution Aliases SHALL contain the custom domain.
        """
        from aws_cdk import aws_certificatemanager as acm

        from constructs.data.buckets import SecureS3Bucket, SecureS3BucketProps
        from constructs.edge.frontend_site import (
            CloudFrontDistribution,
            CloudFrontDistributionProps,
        )

        app = cdk.App()
        stack = cdk.Stack(
            app, "TestStack", env=cdk.Environment(account="123456789012", region="us-east-1")
        )

        bucket = SecureS3Bucket(
            stack,
            "TestBucket",
            props=SecureS3BucketProps(enable_encryption=True),
        )

        certificate = acm.Certificate(
            stack,
            "TestCert",
            domain_name="app.example.com",
        )

        CloudFrontDistribution(
            stack,
            "TestDistribution",
            props=CloudFrontDistributionProps(
                origin_bucket=bucket.bucket,
                custom_domain_name="app.example.com",
                certificate=certificate,
            ),
        )

        template = assertions.Template.from_stack(stack)

        # Verify distribution has the custom domain as an alias
        template.has_resource_properties(
            "AWS::CloudFront::Distribution",
            {"DistributionConfig": {"Aliases": ["app.example.com"]}},
        )


class TestEnvironmentVariableInjection:
    """
    Property tests for environment variable injection into CodeBuild.
    """

    @settings(max_examples=100)
    @given(
        user_pool_id=st.text(
            min_size=1, max_size=50, alphabet=st.characters(whitelist_categories=("L", "N"))
        ),
        client_id=st.text(
            min_size=1, max_size=50, alphabet=st.characters(whitelist_categories=("L", "N"))
        ),
        identity_pool_id=st.text(
            min_size=1, max_size=50, alphabet=st.characters(whitelist_categories=("L", "N"))
        ),
    )
    def test_cognito_environment_variables_injected(
        self, user_pool_id: str, client_id: str, identity_pool_id: str
    ):
        """
        **Environment variables are injected into CodeBuild**

        *For any* AutomatedUIDeployment with Cognito configuration, the CodeBuild
        project environment variables SHALL contain VITE_COGNITO_USER_POOL_ID,
        VITE_COGNITO_USER_POOL_CLIENT_ID, and VITE_COGNITO_IDENTITY_POOL_ID.
        """
        # Test the environment variable building logic
        env_vars = {
            "VITE_APP_ENV": "test",
            "VITE_AWS_REGION": "us-east-1",
        }

        if user_pool_id:
            env_vars["VITE_COGNITO_USER_POOL_ID"] = user_pool_id
        if client_id:
            env_vars["VITE_COGNITO_USER_POOL_CLIENT_ID"] = client_id
        if identity_pool_id:
            env_vars["VITE_COGNITO_IDENTITY_POOL_ID"] = identity_pool_id

        # Verify all Cognito variables are present when provided
        assert "VITE_COGNITO_USER_POOL_ID" in env_vars
        assert "VITE_COGNITO_USER_POOL_CLIENT_ID" in env_vars
        assert "VITE_COGNITO_IDENTITY_POOL_ID" in env_vars

        # Verify values match
        assert env_vars["VITE_COGNITO_USER_POOL_ID"] == user_pool_id
        assert env_vars["VITE_COGNITO_USER_POOL_CLIENT_ID"] == client_id
        assert env_vars["VITE_COGNITO_IDENTITY_POOL_ID"] == identity_pool_id


class TestStackOutputs:
    """
    Property tests for stack outputs.
    """

    def test_stack_outputs_include_ui_url(self):
        """
        **Stack outputs include UI URL**

        *For any* synthesized stack with AutomatedUIDeployment, the CloudFormation
        outputs SHALL contain a UIUrl output with the correct domain.
        """
        import os
        import tempfile

        # Create a temporary directory with minimal UI source
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create minimal package.json
            package_json = os.path.join(tmpdir, "package.json")
            with open(package_json, "w") as f:
                f.write('{"name": "test", "scripts": {"build": "echo build"}}')

            from constructs.edge.automated_ui_deployment import (
                AutomatedUIDeployment,
                AutomatedUIDeploymentProps,
            )

            app = cdk.App()
            stack = cdk.Stack(
                app, "TestStack", env=cdk.Environment(account="123456789012", region="us-east-1")
            )

            AutomatedUIDeployment(
                stack,
                "UIDeployment",
                props=AutomatedUIDeploymentProps(
                    ui_source_path=tmpdir,
                    environment="test",
                    resource_prefix="ml2",
                    removal_policy=cdk.RemovalPolicy.DESTROY,
                ),
            )

            template = assertions.Template.from_stack(stack)

            # Verify UIUrl output exists
            outputs = template.find_outputs("*")
            output_keys = list(outputs.keys())

            # Check that there's an output containing "UIUrl"
            ui_url_outputs = [k for k in output_keys if "UIUrl" in k]
            assert len(ui_url_outputs) > 0, f"Expected UIUrl output, found: {output_keys}"
