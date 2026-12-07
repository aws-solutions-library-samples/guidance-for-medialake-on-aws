"""Property-based tests for NodeLambdaBuild SSM path convention consistency.

Tests that all SSM path methods on NodeLambdaBuild.SSMPaths produce paths
matching the expected convention:
  /{resource_prefix}/{environment}/node-lambdas/{service}/{function}/{suffix}
  /{resource_prefix}/{environment}/node-lambdas/bucket-name

**SSM path convention consistency**
"""

from hypothesis import given, settings
from hypothesis import strategies as st

from constants import NodeLambdaBuild

# =============================================================================
# Strategies for generating test data
# =============================================================================

# Valid identifiers (alphanumeric + hyphens, non-empty)
identifier_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-"),
    min_size=1,
    max_size=20,
)

environment_strategy = st.sampled_from(["dev", "staging", "prod"])


# =============================================================================
# SSM Path Convention Consistency
# =============================================================================


class TestSSMPathConventionConsistency:
    """SSM path convention consistency.

    For any valid resource_prefix, environment, service, and function,
    the NodeLambdaBuild.SSMPaths methods SHALL produce paths matching
    the convention /{resource_prefix}/{environment}/node-lambdas/...

    """

    @settings(max_examples=100)
    @given(
        resource_prefix=identifier_strategy,
        environment=environment_strategy,
        service=identifier_strategy,
        function=identifier_strategy,
    )
    def test_ssm_paths_follow_convention(
        self,
        resource_prefix: str,
        environment: str,
        service: str,
        function: str,
    ):
        """All per-function SSM paths follow /{resource_prefix}/{environment}/node-lambdas/{service}/{function}/{suffix}."""
        base = f"/{resource_prefix}/{environment}/node-lambdas"

        assert (
            NodeLambdaBuild.SSMPaths.artifact_s3_key(
                resource_prefix, environment, service, function
            )
            == f"{base}/{service}/{function}/s3-key"
        )
        assert (
            NodeLambdaBuild.SSMPaths.artifact_hash(resource_prefix, environment, service, function)
            == f"{base}/{service}/{function}/s3-hash"
        )
        assert (
            NodeLambdaBuild.SSMPaths.built_at(resource_prefix, environment, service, function)
            == f"{base}/{service}/{function}/built-at"
        )
        assert (
            NodeLambdaBuild.SSMPaths.bucket_name(resource_prefix, environment)
            == f"{base}/bucket-name"
        )

    @settings(max_examples=100)
    @given(
        resource_prefix=identifier_strategy,
        environment=environment_strategy,
        service=identifier_strategy,
        function=identifier_strategy,
    )
    def test_ssm_paths_start_with_slash(
        self,
        resource_prefix: str,
        environment: str,
        service: str,
        function: str,
    ):
        """All SSM paths start with a leading slash (SSM convention)."""
        assert NodeLambdaBuild.SSMPaths.artifact_s3_key(
            resource_prefix, environment, service, function
        ).startswith("/")
        assert NodeLambdaBuild.SSMPaths.artifact_hash(
            resource_prefix, environment, service, function
        ).startswith("/")
        assert NodeLambdaBuild.SSMPaths.built_at(
            resource_prefix, environment, service, function
        ).startswith("/")
        assert NodeLambdaBuild.SSMPaths.bucket_name(resource_prefix, environment).startswith("/")

    @settings(max_examples=100)
    @given(
        resource_prefix=identifier_strategy,
        environment=environment_strategy,
    )
    def test_bucket_name_path_convention(
        self,
        resource_prefix: str,
        environment: str,
    ):
        """bucket_name() produces /{resource_prefix}/{environment}/node-lambdas/bucket-name."""
        expected = f"/{resource_prefix}/{environment}/node-lambdas/bucket-name"
        assert NodeLambdaBuild.SSMPaths.bucket_name(resource_prefix, environment) == expected

    @settings(max_examples=100)
    @given(
        resource_prefix=identifier_strategy,
        environment=environment_strategy,
        service=identifier_strategy,
        function=identifier_strategy,
    )
    def test_per_function_paths_share_common_prefix(
        self,
        resource_prefix: str,
        environment: str,
        service: str,
        function: str,
    ):
        """All per-function SSM paths share the same base prefix."""
        common_prefix = f"/{resource_prefix}/{environment}/node-lambdas/{service}/{function}/"

        assert NodeLambdaBuild.SSMPaths.artifact_s3_key(
            resource_prefix, environment, service, function
        ).startswith(common_prefix)
        assert NodeLambdaBuild.SSMPaths.artifact_hash(
            resource_prefix, environment, service, function
        ).startswith(common_prefix)
        assert NodeLambdaBuild.SSMPaths.built_at(
            resource_prefix, environment, service, function
        ).startswith(common_prefix)
