"""Property-based tests for Pre-Deployment Validation.

Tests the correctness properties of the log group cleanup Lambda,
including pattern construction and deletion behavior.

"""

import os
from unittest.mock import MagicMock, patch

import pytest
from aws_cdk import assertions
from hypothesis import given, settings
from hypothesis import strategies as st

# =============================================================================
# Strategies for generating test data
# =============================================================================

# Valid resource prefixes (alphanumeric with hyphens, lowercase)
resource_prefix_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789"),
    min_size=2,
    max_size=20,
).filter(lambda x: x.strip() and x[0].isalpha())

# Valid environments
environment_strategy = st.sampled_from(["dev", "staging", "prod", "test"])

# Valid log group names (following AWS naming conventions)
log_group_name_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-_/"),
    min_size=1,
    max_size=100,
).filter(lambda x: x.strip() and not x.startswith("-"))


# =============================================================================
# Log group pattern constructed from environment variables
# =============================================================================


class TestLogGroupPatternConstruction:
    """Log group pattern constructed from environment variables.

    *For any* resource_prefix and environment values passed as environment
    variables, the cleanup Lambda SHALL construct the log group pattern
    as `{resource_prefix}-{environment}`.

    """

    @settings(max_examples=100, deadline=None)
    @given(
        resource_prefix=resource_prefix_strategy,
        environment=environment_strategy,
    )
    def test_pattern_constructed_from_env_vars(
        self,
        resource_prefix: str,
        environment: str,
    ):
        """Patterns are correctly constructed from environment variables."""
        # Import here to avoid module-level import issues
        from validation.cleanup.handler import get_log_group_patterns

        with patch.dict(
            os.environ,
            {"RESOURCE_PREFIX": resource_prefix, "ENVIRONMENT": environment},
        ):
            patterns = get_log_group_patterns()
            base = f"{resource_prefix}-{environment}"
            # Every returned pattern must end with the base pattern
            assert all(p.endswith(base) for p in patterns)
            # The well-known service prefixes are covered
            assert f"/aws/lambda/{base}" in patterns
            assert f"/aws/vendedlogs/states/{base}" in patterns

    @settings(max_examples=100, deadline=None)
    @given(
        resource_prefix=resource_prefix_strategy,
        environment=environment_strategy,
    )
    def test_pattern_contains_both_components(
        self,
        resource_prefix: str,
        environment: str,
    ):
        """Each pattern contains both resource_prefix and environment."""
        from validation.cleanup.handler import get_log_group_patterns

        with patch.dict(
            os.environ,
            {"RESOURCE_PREFIX": resource_prefix, "ENVIRONMENT": environment},
        ):
            patterns = get_log_group_patterns()
            for pattern in patterns:
                assert resource_prefix in pattern
                assert environment in pattern
                assert "-" in pattern  # Separator is present

    def test_missing_resource_prefix_raises_error(self):
        """Missing RESOURCE_PREFIX raises ValueError."""
        from validation.cleanup.handler import get_log_group_patterns

        with patch.dict(os.environ, {"ENVIRONMENT": "dev"}, clear=True):
            with pytest.raises(ValueError, match="RESOURCE_PREFIX"):
                get_log_group_patterns()

    def test_missing_environment_raises_error(self):
        """Missing ENVIRONMENT raises ValueError."""
        from validation.cleanup.handler import get_log_group_patterns

        with patch.dict(os.environ, {"RESOURCE_PREFIX": "mlake"}, clear=True):
            with pytest.raises(ValueError, match="ENVIRONMENT"):
                get_log_group_patterns()


# =============================================================================
# All matching log groups are deleted
# =============================================================================


class TestAllMatchingLogGroupsDeleted:
    """All matching log groups are deleted.

    *For any* non-empty list of log groups returned by `describe_log_groups`,
    the cleanup Lambda SHALL call `delete_log_group` for each log group
    in the list.

    """

    @settings(max_examples=50, deadline=None)
    @given(
        log_groups=st.lists(
            log_group_name_strategy,
            min_size=1,
            max_size=10,
            unique=True,
        ),
    )
    def test_delete_called_for_each_log_group(self, log_groups: list[str]):
        """delete_log_group is called for each matching log group."""
        from validation.cleanup.handler import cleanup_log_groups

        mock_client = MagicMock()

        # Mock list_matching_log_groups to return our test log groups
        with patch(
            "validation.cleanup.handler.list_matching_log_groups",
            return_value=log_groups,
        ):
            with patch(
                "validation.cleanup.handler.boto3.client",
                return_value=mock_client,
            ):
                with patch(
                    "validation.cleanup.handler.delete_log_group",
                    return_value=(True, None),
                ) as mock_delete:
                    cleanup_log_groups("test-pattern")

                    # Verify delete was called for each log group
                    assert mock_delete.call_count == len(log_groups)

                    # Verify each log group was passed to delete
                    deleted_names = [call[0][1] for call in mock_delete.call_args_list]
                    assert set(deleted_names) == set(log_groups)

    def test_empty_list_returns_zero_deletions(self):
        """Empty log group list returns zero deletions."""
        from validation.cleanup.handler import cleanup_log_groups

        mock_client = MagicMock()

        with patch(
            "validation.cleanup.handler.list_matching_log_groups",
            return_value=[],
        ):
            with patch(
                "validation.cleanup.handler.boto3.client",
                return_value=mock_client,
            ):
                result = cleanup_log_groups("test-pattern")

                assert result.deleted_count == 0
                assert result.failed_count == 0
                assert result.status == "success"


# =============================================================================
# Deletion failures don't stop processing
# =============================================================================


class TestDeletionFailuresContinueProcessing:
    """Deletion failures don't stop processing.

    *For any* set of log groups where some deletions fail, the cleanup
    Lambda SHALL continue processing remaining log groups and return
    a summary including both successful and failed deletions.

    """

    @settings(max_examples=50, deadline=None)
    @given(
        log_groups=st.lists(
            log_group_name_strategy,
            min_size=2,
            max_size=10,
            unique=True,
        ),
        fail_indices=st.lists(
            st.integers(min_value=0, max_value=9),
            min_size=1,
            max_size=5,
            unique=True,
        ),
    )
    def test_continues_after_failure(
        self,
        log_groups: list[str],
        fail_indices: list[int],
    ):
        """Processing continues after deletion failures."""
        from validation.cleanup.handler import cleanup_log_groups

        # Adjust fail_indices to be within bounds
        fail_indices = [i % len(log_groups) for i in fail_indices]
        fail_set = set(fail_indices)

        mock_client = MagicMock()

        def mock_delete(client, log_group_name):
            idx = log_groups.index(log_group_name)
            if idx in fail_set:
                return (False, "Simulated error")
            return (True, None)

        with patch(
            "validation.cleanup.handler.list_matching_log_groups",
            return_value=log_groups,
        ):
            with patch(
                "validation.cleanup.handler.boto3.client",
                return_value=mock_client,
            ):
                with patch(
                    "validation.cleanup.handler.delete_log_group",
                    side_effect=mock_delete,
                ):
                    result = cleanup_log_groups("test-pattern")

                    # All log groups should be processed
                    total_processed = result.deleted_count + result.failed_count
                    assert total_processed == len(log_groups)

                    # Failed count should match expected failures
                    assert result.failed_count == len(fail_set)

                    # Successful count should be the rest
                    assert result.deleted_count == len(log_groups) - len(fail_set)

    @settings(max_examples=50, deadline=None)
    @given(
        log_groups=st.lists(
            log_group_name_strategy,
            min_size=2,
            max_size=10,
            unique=True,
        ),
    )
    def test_partial_failure_status(self, log_groups: list[str]):
        """Status is 'partial_failure' when some deletions fail."""
        from validation.cleanup.handler import cleanup_log_groups

        mock_client = MagicMock()

        # First deletion fails, rest succeed
        call_count = [0]

        def mock_delete(client, log_group_name):
            call_count[0] += 1
            if call_count[0] == 1:
                return (False, "First one fails")
            return (True, None)

        with patch(
            "validation.cleanup.handler.list_matching_log_groups",
            return_value=log_groups,
        ):
            with patch(
                "validation.cleanup.handler.boto3.client",
                return_value=mock_client,
            ):
                with patch(
                    "validation.cleanup.handler.delete_log_group",
                    side_effect=mock_delete,
                ):
                    result = cleanup_log_groups("test-pattern")

                    assert result.status == "partial_failure"
                    assert result.failed_count == 1
                    assert result.deleted_count == len(log_groups) - 1

    def test_all_success_returns_success_status(self):
        """Status is 'success' when all deletions succeed."""
        from validation.cleanup.handler import cleanup_log_groups

        log_groups = ["log-group-1", "log-group-2", "log-group-3"]
        mock_client = MagicMock()

        with patch(
            "validation.cleanup.handler.list_matching_log_groups",
            return_value=log_groups,
        ):
            with patch(
                "validation.cleanup.handler.boto3.client",
                return_value=mock_client,
            ):
                with patch(
                    "validation.cleanup.handler.delete_log_group",
                    return_value=(True, None),
                ):
                    result = cleanup_log_groups("test-pattern")

                    assert result.status == "success"
                    assert result.deleted_count == 3
                    assert result.failed_count == 0


# =============================================================================
# Self-Exclusion: validation stack never deletes its own log groups
# =============================================================================


class TestSelfExclusionOfOwnLogGroups:
    """The cleanup Lambda must never delete the validation stack's own log groups.

    Deleting the Step Function's vended log group (or the cleanup / provider
    Lambda log groups) out-of-band breaks the next CloudFormation update with
    an "Unable to retrieve Arn attribute for AWS::Logs::LogGroup" error.
    """

    @settings(max_examples=100, deadline=None)
    @given(
        resource_prefix=resource_prefix_strategy,
        environment=environment_strategy,
    )
    def test_protected_log_groups_constructed(
        self,
        resource_prefix: str,
        environment: str,
    ):
        """Protected set contains the two self-owned Lambda log groups."""
        from validation.cleanup.handler import get_protected_log_groups

        with patch.dict(
            os.environ,
            {"RESOURCE_PREFIX": resource_prefix, "ENVIRONMENT": environment},
        ):
            protected = get_protected_log_groups()
            base = f"{resource_prefix}-{environment}"
            # The Step Function log group uses a CloudFormation-generated name,
            # so it is no longer protected by explicit name.
            assert f"/aws/vendedlogs/states/{base}-validation" not in protected
            assert f"/aws/lambda/{base}-validation-cleanup" in protected
            assert f"/aws/lambda/{base}-validation-handler" in protected

    def test_protected_log_groups_are_never_deleted(self):
        """cleanup_log_groups skips protected log groups."""
        from validation.cleanup.handler import cleanup_log_groups

        protected = {
            "/aws/vendedlogs/states/mlake-dev-validation",
            "/aws/lambda/mlake-dev-validation-cleanup",
            "/aws/lambda/mlake-dev-validation-handler",
        }
        # Mix of protected and deletable log groups
        log_groups = list(protected) + [
            "/aws/lambda/mlake-dev-assets-api",
            "/aws/lambda/mlake-dev-teams-api",
        ]

        mock_client = MagicMock()

        with patch(
            "validation.cleanup.handler.list_matching_log_groups",
            return_value=log_groups,
        ):
            with patch(
                "validation.cleanup.handler.boto3.client",
                return_value=mock_client,
            ):
                with patch(
                    "validation.cleanup.handler.delete_log_group",
                    return_value=(True, None),
                ) as mock_delete:
                    result = cleanup_log_groups("mlake-dev", protected)

                    deleted_names = {call[0][1] for call in mock_delete.call_args_list}
                    # No protected group should ever be deleted
                    assert deleted_names.isdisjoint(protected)
                    # Only the non-protected groups are deleted
                    assert deleted_names == {
                        "/aws/lambda/mlake-dev-assets-api",
                        "/aws/lambda/mlake-dev-teams-api",
                    }
                    assert result.deleted_count == 2

    def test_no_protected_set_deletes_everything(self):
        """Without a protected set, all matching log groups are deleted (back-compat)."""
        from validation.cleanup.handler import cleanup_log_groups

        log_groups = ["/aws/lambda/mlake-dev-a", "/aws/lambda/mlake-dev-b"]
        mock_client = MagicMock()

        with patch(
            "validation.cleanup.handler.list_matching_log_groups",
            return_value=log_groups,
        ):
            with patch(
                "validation.cleanup.handler.boto3.client",
                return_value=mock_client,
            ):
                with patch(
                    "validation.cleanup.handler.delete_log_group",
                    return_value=(True, None),
                ) as mock_delete:
                    result = cleanup_log_groups("mlake-dev")
                    assert mock_delete.call_count == 2
                    assert result.deleted_count == 2


# =============================================================================
# CleanupResult Tests
# =============================================================================


class TestCleanupResult:
    """Tests for CleanupResult dataclass."""

    def test_to_dict_contains_all_fields(self):
        """to_dict returns all expected fields."""
        from validation.cleanup.handler import CleanupResult

        result = CleanupResult(
            status="partial_failure",
            deleted_count=5,
            failed_count=2,
            deleted_log_groups=["log-1", "log-2"],
            failed_log_groups=[{"name": "log-3", "error": "test error"}],
        )

        result_dict = result.to_dict()

        assert result_dict["status"] == "partial_failure"
        assert result_dict["deleted_count"] == 5
        assert result_dict["failed_count"] == 2
        assert result_dict["deleted_log_groups"] == ["log-1", "log-2"]
        assert result_dict["failed_log_groups"] == [{"name": "log-3", "error": "test error"}]

    def test_default_values(self):
        """Default values are correct."""
        from validation.cleanup.handler import CleanupResult

        result = CleanupResult()

        assert result.status == "success"
        assert result.deleted_count == 0
        assert result.failed_count == 0
        assert result.deleted_log_groups == []
        assert result.failed_log_groups == []


# =============================================================================
# Constants Tests
# =============================================================================


class TestPreDeploymentValidationConstants:
    """Tests for PreDeploymentValidation constants."""

    @settings(max_examples=100, deadline=None)
    @given(
        resource_prefix=resource_prefix_strategy,
        environment=environment_strategy,
    )
    def test_get_log_group_pattern(
        self,
        resource_prefix: str,
        environment: str,
    ):
        """get_log_group_pattern returns correct pattern."""
        from constants import PreDeploymentValidation

        pattern = PreDeploymentValidation.get_log_group_pattern(resource_prefix, environment)
        expected = f"{resource_prefix}-{environment}"
        assert pattern == expected

    @settings(max_examples=100, deadline=None)
    @given(
        resource_prefix=resource_prefix_strategy,
        environment=environment_strategy,
    )
    def test_get_all_log_group_patterns(
        self,
        resource_prefix: str,
        environment: str,
    ):
        """get_all_log_group_patterns returns patterns for all prefixes."""
        from constants import PreDeploymentValidation

        patterns = PreDeploymentValidation.get_all_log_group_patterns(resource_prefix, environment)

        # Should have patterns for each LOG_GROUP_PREFIXES entry
        assert len(patterns) == len(PreDeploymentValidation.LOG_GROUP_PREFIXES)

        # Each pattern should contain the base pattern
        base_pattern = f"{resource_prefix}-{environment}"
        for pattern in patterns:
            assert base_pattern in pattern

    def test_ssm_paths_state_machine_arn(self):
        """SSM path for state machine ARN follows convention."""
        from constants import PreDeploymentValidation

        path = PreDeploymentValidation.SSMPaths.state_machine_arn("medialake", "dev")
        assert path == "/medialake/dev/validation/state-machine-arn"

    def test_ssm_paths_cleanup_lambda_arn(self):
        """SSM path for cleanup Lambda ARN follows convention."""
        from constants import PreDeploymentValidation

        path = PreDeploymentValidation.SSMPaths.cleanup_lambda_arn("medialake", "prod")
        assert path == "/medialake/prod/validation/cleanup-lambda-arn"


# =============================================================================
# IAM permissions follow least privilege
# =============================================================================


class TestIAMPermissionsLeastPrivilege:
    """IAM permissions follow least privilege.

    *For any* PreDeploymentValidationConstruct, the cleanup Lambda's IAM role
    SHALL only contain permissions for `logs:DescribeLogGroups`,
    `logs:DeleteLogGroup`, `states:StartExecution`, and `states:DescribeExecution`.

    """

    @pytest.fixture
    def stack_with_construct(self):
        """Create a stack with the PreDeploymentValidationConstruct."""
        from aws_cdk import App, Stack, assertions

        from constructs.compute.pre_deployment_validation import (
            PreDeploymentValidationConstruct,
            PreDeploymentValidationProps,
        )

        app = App()
        stack = Stack(app, "TestStack")

        PreDeploymentValidationConstruct(
            stack,
            "Validation",
            props=PreDeploymentValidationProps(
                environment="dev",
                resource_prefix="ml2",
            ),
        )

        return assertions.Template.from_stack(stack)

    def test_cleanup_lambda_has_describe_log_groups_permission(self, stack_with_construct):
        """Cleanup Lambda has logs:DescribeLogGroups permission."""
        template = stack_with_construct

        # Find IAM policies with logs:DescribeLogGroups
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Action": "logs:DescribeLogGroups",
                                    "Effect": "Allow",
                                    "Resource": "*",
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_cleanup_lambda_has_delete_log_group_permission(self, stack_with_construct):
        """Cleanup Lambda has logs:DeleteLogGroup permission scoped to pattern."""
        template = stack_with_construct

        # Find IAM policies with logs:DeleteLogGroup
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Action": "logs:DeleteLogGroup",
                                    "Effect": "Allow",
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_provider_lambda_has_step_function_permissions(self, stack_with_construct):
        """Provider Lambda has states:StartExecution and states:DescribeExecution."""
        template = stack_with_construct

        # The construct creates two separate policy statements: one for
        # StartExecution (scoped to the state machine ARN) and one for
        # DescribeExecution (scoped to the execution ARN pattern).
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Action": "states:StartExecution",
                                    "Effect": "Allow",
                                }
                            )
                        ]
                    )
                }
            },
        )
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Action": "states:DescribeExecution",
                                    "Effect": "Allow",
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_state_machine_is_created(self, stack_with_construct):
        """Step Function state machine is created."""
        template = stack_with_construct
        template.resource_count_is("AWS::StepFunctions::StateMachine", 1)

    def test_cleanup_lambda_is_created(self, stack_with_construct):
        """Cleanup Lambda function is created."""
        template = stack_with_construct
        # Should have at least 2 Lambda functions (cleanup + provider)
        lambdas = template.find_resources("AWS::Lambda::Function")
        assert len(lambdas) >= 2

    def test_ssm_parameters_are_created(self, stack_with_construct):
        """SSM parameters are created for cross-stack reference."""
        template = stack_with_construct

        # Should have SSM parameters for state machine ARN and cleanup Lambda ARN
        ssm_params = template.find_resources("AWS::SSM::Parameter")
        assert len(ssm_params) >= 2


# =============================================================================
# Stack naming follows convention
# =============================================================================


class TestStackNamingConvention:
    """Stack naming follows convention.

    *For any* valid environment and resource_prefix values, the stack name
    SHALL match the pattern `{resource_prefix}-{environment}-PreDeploymentValidationStack`.

    """

    @settings(max_examples=50, deadline=None)
    @given(
        resource_prefix=resource_prefix_strategy,
        environment=environment_strategy,
    )
    def test_stack_name_follows_convention(
        self,
        resource_prefix: str,
        environment: str,
    ):
        """Stack name follows the naming convention."""
        from aws_cdk import App

        from stacks.pre_deployment_validation_stack import (
            PreDeploymentValidationStack,
            PreDeploymentValidationStackProps,
        )

        app = App()
        stack_name = f"{resource_prefix}-{environment}-PreDeploymentValidationStack"

        stack = PreDeploymentValidationStack(
            app,
            stack_name,
            props=PreDeploymentValidationStackProps(
                environment=environment,
                resource_prefix=resource_prefix,
            ),
        )

        # Verify the stack name matches the convention
        assert stack.stack_name == stack_name
        assert resource_prefix in stack.stack_name
        assert environment in stack.stack_name
        assert "PreDeploymentValidationStack" in stack.stack_name


# =============================================================================
# Stack Creation Unit Tests
# =============================================================================


class TestPreDeploymentValidationStackCreation:
    """Unit tests for PreDeploymentValidationStack creation."""

    def test_stack_requires_props(self):
        """Stack requires PreDeploymentValidationStackProps."""
        from aws_cdk import App

        from stacks.pre_deployment_validation_stack import (
            PreDeploymentValidationStack,
        )

        app = App()

        with pytest.raises(ValueError, match="PreDeploymentValidationStackProps is required"):
            PreDeploymentValidationStack(
                app,
                "TestStack",
                props=None,
            )

    def test_stack_creates_ssm_parameters(self):
        """Stack creates SSM parameters for cross-stack reference."""
        from aws_cdk import App, assertions

        from stacks.pre_deployment_validation_stack import (
            PreDeploymentValidationStack,
            PreDeploymentValidationStackProps,
        )

        app = App()
        stack = PreDeploymentValidationStack(
            app,
            "TestStack",
            props=PreDeploymentValidationStackProps(
                environment="dev",
                resource_prefix="ml2",
            ),
        )

        template = assertions.Template.from_stack(stack)

        # Should have SSM parameters
        ssm_params = template.find_resources("AWS::SSM::Parameter")
        assert len(ssm_params) >= 2

    def test_stack_creates_cloudformation_outputs(self):
        """Stack creates CloudFormation outputs for monitoring."""
        from aws_cdk import App, assertions

        from stacks.pre_deployment_validation_stack import (
            PreDeploymentValidationStack,
            PreDeploymentValidationStackProps,
        )

        app = App()
        stack = PreDeploymentValidationStack(
            app,
            "TestStack",
            props=PreDeploymentValidationStackProps(
                environment="dev",
                resource_prefix="ml2",
            ),
        )

        template = assertions.Template.from_stack(stack)

        # Should have outputs for state machine ARN, cleanup Lambda ARN, etc.
        outputs = template.find_outputs("*")
        assert len(outputs) >= 3

    def test_stack_creates_state_machine(self):
        """Stack creates Step Function state machine."""
        from aws_cdk import App, assertions

        from stacks.pre_deployment_validation_stack import (
            PreDeploymentValidationStack,
            PreDeploymentValidationStackProps,
        )

        app = App()
        stack = PreDeploymentValidationStack(
            app,
            "TestStack",
            props=PreDeploymentValidationStackProps(
                environment="dev",
                resource_prefix="ml2",
            ),
        )

        template = assertions.Template.from_stack(stack)
        template.resource_count_is("AWS::StepFunctions::StateMachine", 1)

    def test_stack_creates_lambda_functions(self):
        """Stack creates Lambda functions for cleanup and provider."""
        from aws_cdk import App, assertions

        from stacks.pre_deployment_validation_stack import (
            PreDeploymentValidationStack,
            PreDeploymentValidationStackProps,
        )

        app = App()
        stack = PreDeploymentValidationStack(
            app,
            "TestStack",
            props=PreDeploymentValidationStackProps(
                environment="dev",
                resource_prefix="ml2",
            ),
        )

        template = assertions.Template.from_stack(stack)

        # Should have at least 2 Lambda functions (cleanup + provider)
        lambdas = template.find_resources("AWS::Lambda::Function")
        assert len(lambdas) >= 2

    def test_stack_creates_custom_resource(self):
        """Stack creates Custom Resource for triggering validation."""
        from aws_cdk import App, assertions

        from stacks.pre_deployment_validation_stack import (
            PreDeploymentValidationStack,
            PreDeploymentValidationStackProps,
        )

        app = App()
        stack = PreDeploymentValidationStack(
            app,
            "TestStack",
            props=PreDeploymentValidationStackProps(
                environment="dev",
                resource_prefix="ml2",
            ),
        )

        template = assertions.Template.from_stack(stack)

        # Should have Custom Resource
        custom_resources = template.find_resources("AWS::CloudFormation::CustomResource")
        assert len(custom_resources) >= 1

    def test_validation_construct_property(self):
        """Stack exposes validation_construct property."""
        from aws_cdk import App

        from stacks.pre_deployment_validation_stack import (
            PreDeploymentValidationStack,
            PreDeploymentValidationStackProps,
        )

        app = App()
        stack = PreDeploymentValidationStack(
            app,
            "TestStack",
            props=PreDeploymentValidationStackProps(
                environment="dev",
                resource_prefix="ml2",
            ),
        )

        # Should have validation_construct property
        assert hasattr(stack, "validation_construct")
        assert stack.validation_construct is not None


# =============================================================================
# Runtime-provisioned pipeline log groups must survive the cleanup
# =============================================================================


class TestRuntimeProvisionedLogGroupsArePreserved:
    """The cleanup exists to clear ORPHANS that block a CloudFormation CREATE.

    Per-pipeline node/trigger Lambda log groups and per-pipeline Step Functions
    log groups are created by the Deploy Lambda at pipeline-deploy time, not by
    CloudFormation. No CloudFormation resource ever declares those names, so
    they cannot cause the ``AlreadyExists`` conflict this Lambda prevents — but
    they DO hold the per-step logs, outputs and execution history the execution
    detail and replay surfaces read, and the subscription filter feeding the
    step-lifecycle ingest. Deleting them made every deployment silently wipe
    pipeline observability.
    """

    _ENV = {"RESOURCE_PREFIX": "mlake", "ENVIRONMENT": "dev"}

    @pytest.mark.parametrize(
        "log_group",
        [
            # Per-pipeline node Lambda.
            "/aws/lambda/mlake-dev-pipe-abc12345-transcode",
            # Per-pipeline trigger Lambda.
            "/aws/lambda/mlake-dev-pipe-abc12345-trigger",
            # Per-pipeline Step Functions execution history.
            "/aws/vendedlogs/states/mlake-dev-pipe/tenant/t-1/pipeline/p-1",
        ],
    )
    def test_runtime_groups_are_recognised(self, log_group: str):
        from validation.cleanup.handler import is_runtime_provisioned

        with patch.dict(os.environ, self._ENV):
            assert is_runtime_provisioned(log_group) is True

    @pytest.mark.parametrize(
        "log_group",
        [
            # CDK-declared pipeline workers use "-pipeline", not "-pipe-".
            "/aws/lambda/mlake-dev-pipeline-deploy-worker",
            "/aws/lambda/mlake-dev-pipeline-sfn-events-ingest",
            "/aws/lambda/mlake-dev-pipeline-step-io-ingest",
            "/aws/lambda/mlake-dev-pipelines-api",
            # Unrelated services.
            "/aws/lambda/mlake-dev-assets-api",
            # Another environment's runtime group must not be matched either.
            "/aws/lambda/mlake-prod-pipe-abc12345-transcode",
        ],
    )
    def test_cdk_owned_groups_are_still_deletable(self, log_group: str):
        """The "-pipe-" vs "-pipeline" distinction is what keeps this precise.

        A CDK-declared log group DOES cause AlreadyExists on CREATE, so
        over-preserving would defeat the whole purpose of the cleanup.
        """
        from validation.cleanup.handler import is_runtime_provisioned

        with patch.dict(os.environ, self._ENV):
            assert is_runtime_provisioned(log_group) is False

    def test_missing_env_never_preserves_by_accident(self):
        """Without the prefix/env there is no way to classify — do not guess."""
        from validation.cleanup.handler import is_runtime_provisioned

        with patch.dict(os.environ, {"RESOURCE_PREFIX": "", "ENVIRONMENT": ""}):
            assert is_runtime_provisioned("/aws/lambda/mlake-dev-pipe-a-b") is False

    def test_cleanup_deletes_orphans_but_not_pipeline_logs(self):
        from validation.cleanup.handler import cleanup_log_groups

        preserved = [
            "/aws/lambda/mlake-dev-pipe-abc12345-transcode",
            "/aws/vendedlogs/states/mlake-dev-pipe/tenant/t-1/pipeline/p-1",
            "/aws/lambda/mlake-dev-validation-cleanup",
        ]
        deletable = [
            "/aws/lambda/mlake-dev-pipeline-deploy-worker",
            "/aws/lambda/mlake-dev-assets-api",
        ]

        with patch.dict(os.environ, self._ENV):
            with patch(
                "validation.cleanup.handler.list_matching_log_groups",
                return_value=preserved + deletable,
            ):
                with patch("validation.cleanup.handler.boto3.client", return_value=MagicMock()):
                    with patch(
                        "validation.cleanup.handler.delete_log_group",
                        return_value=(True, None),
                    ) as mock_delete:
                        result = cleanup_log_groups("mlake-dev")

        deleted = {call[0][1] for call in mock_delete.call_args_list}
        assert deleted == set(deletable)
        assert result.deleted_count == len(deletable)

    def test_a_pipeline_only_batch_deletes_nothing(self):
        from validation.cleanup.handler import cleanup_log_groups

        with patch.dict(os.environ, self._ENV):
            with patch(
                "validation.cleanup.handler.list_matching_log_groups",
                return_value=["/aws/vendedlogs/states/mlake-dev-pipe/tenant/t/pipeline/p"],
            ):
                with patch("validation.cleanup.handler.boto3.client", return_value=MagicMock()):
                    with patch(
                        "validation.cleanup.handler.delete_log_group",
                        return_value=(True, None),
                    ) as mock_delete:
                        result = cleanup_log_groups("mlake-dev")

        mock_delete.assert_not_called()
        assert result.deleted_count == 0
