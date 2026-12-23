"""Unit tests for pipeline domain models.

Tests dataclass creation, enum values, default values, and NON_RETRYABLE_ERRORS.

"""

from __future__ import annotations

from domain.models import (
    NON_RETRYABLE_ERRORS,
    DeploymentStatus,
    EdgeConfig,
    Execution,
    ExecutionPattern,
    ExecutionStatus,
    NodeCategory,
    NodeConfig,
    Pipeline,
    PipelineConfiguration,
    PipelineSettings,
    RetryPolicy,
    TriggerConfig,
    VariableDefinition,
    VariableType,
    VariableValidations,
)


class TestDeploymentStatus:
    def test_all_stages_present(self):
        expected = {
            "draft",
            "initializing",
            "validating",
            "provisioning",
            "creating_resources",
            "processing_nodes",
            "building_asl",
            "creating_state_machine",
            "creating_event_rules",
            "finalizing",
            "deployed",
            "failed",
            "deleting",
            "deleted",
            "paused",
        }
        actual = {s.value for s in DeploymentStatus}
        assert actual == expected

    def test_string_value(self):
        assert DeploymentStatus.DEPLOYED == "deployed"
        assert DeploymentStatus.FAILED == "failed"


class TestExecutionStatus:
    def test_all_statuses_present(self):
        expected = {"running", "succeeded", "failed", "timed_out", "aborted", "cached"}
        actual = {s.value for s in ExecutionStatus}
        assert actual == expected


class TestNodeCategory:
    # The 11 canonical intent-based categories.
    CANONICAL = {
        "trigger",
        "media_processing",
        "content_analysis",
        "content_generation",
        "data_transformation",
        "review",
        "entities",
        "asset_operations",
        "collections",
        "third_party_integration",
        "flow",
    }
    # Legacy categories retained for backward-compat with pipelines/templates
    # authored before the taxonomy was canonicalized (e.g. the Default Video
    # template). See the NodeCategory docstring.
    LEGACY = {"transform", "condition"}

    def test_canonical_plus_legacy_categories(self):
        assert len(NodeCategory) == len(self.CANONICAL) + len(self.LEGACY)

    def test_all_categories_present(self):
        actual = {c.value for c in NodeCategory}
        assert actual == self.CANONICAL | self.LEGACY


class TestExecutionPattern:
    def test_all_patterns_present(self):
        # `eventbridge` belongs here even though the ASL generator has no branch for
        # it: it is a TRIGGER-tier pattern, provisioned as an EventBridge rule rather
        # than compiled into a Task. The enum carries the value so that
        # `ExecutionPattern(str)` round-trips a seeded eventbridge node instead of
        # coercing to None and falling through to a plain Lambda Task — see the
        # comment on the member itself. Parity with nodes.domain.models is asserted
        # separately by test_execution_pattern_parity.py.
        expected = {
            "lambda",
            "ecs_fargate",
            "aws_batch",
            "agentcore",
            "human_approval",
            "task_token",
            "eventbridge",
        }
        actual = {p.value for p in ExecutionPattern}
        assert actual == expected


class TestVariableType:
    def test_all_types_present(self):
        expected = {"string", "number", "boolean"}
        actual = {t.value for t in VariableType}
        assert actual == expected


class TestNonRetryableErrors:
    def test_contains_expected_errors(self):
        assert "CircuitBreakerOpen" in NON_RETRYABLE_ERRORS
        assert "States.Timeout" in NON_RETRYABLE_ERRORS
        assert "ValidationError" in NON_RETRYABLE_ERRORS

    def test_contains_non_retryable_contract_classes(self):
        """The three non-retryable contract error classes are included."""
        assert "NodePermanentError" in NON_RETRYABLE_ERRORS
        assert "NodeContractError" in NON_RETRYABLE_ERRORS
        assert "NodeCredentialError" in NON_RETRYABLE_ERRORS

    def test_is_frozenset(self):
        assert isinstance(NON_RETRYABLE_ERRORS, frozenset)

    def test_exactly_six_errors(self):
        assert len(NON_RETRYABLE_ERRORS) == 6


class TestRetryPolicy:
    def test_defaults(self):
        """Every field unset means inherit."""
        policy = RetryPolicy()
        assert policy.max_attempts is None
        assert policy.backoff_rate is None
        assert policy.interval_seconds is None
        assert not hasattr(policy, "timeout_seconds")
        assert not hasattr(policy, "retryable_errors")

    def test_custom_values(self):
        policy = RetryPolicy(max_attempts=5, backoff_rate=1.5, interval_seconds=10)
        assert policy.max_attempts == 5
        assert policy.backoff_rate == 1.5
        assert policy.interval_seconds == 10


class TestNodeConfig:
    def test_creation_with_required_fields(self):
        node = NodeConfig(
            instance_id="n_abcd1234",
            node_type="transcode-media",
            alias="transcode_media",
            category=NodeCategory.MEDIA_PROCESSING,
            execution_pattern=ExecutionPattern.LAMBDA,
        )
        assert node.instance_id == "n_abcd1234"
        assert node.node_type == "transcode-media"
        assert node.category == NodeCategory.MEDIA_PROCESSING

    def test_default_values(self):
        node = NodeConfig(
            instance_id="n_00000001",
            node_type="test-node",
            alias="test",
            category=NodeCategory.TRIGGER,
            execution_pattern=ExecutionPattern.LAMBDA,
        )
        assert node.position == {}
        assert node.configuration == {}
        assert node.retry_policy is None
        assert node.version is None


class TestEdgeConfig:
    def test_creation(self):
        edge = EdgeConfig(
            id="e_001",
            source="n_00000001",
            source_handle="output",
            target="n_00000002",
            target_handle="input",
            data_type="video",
        )
        assert edge.source == "n_00000001"
        assert edge.target == "n_00000002"
        assert edge.data_type == "video"

    def test_default_is_primary(self):
        edge = EdgeConfig(
            id="e_001",
            source="n_1",
            source_handle="o",
            target="n_2",
            target_handle="i",
            data_type="any",
        )
        assert edge.is_primary is False


class TestPipelineSettings:
    def test_defaults(self):
        settings = PipelineSettings()
        # Unset: each step falls back to its node's own max_retries (R44).
        assert settings.retry_attempts is None
        # Unset = no run deadline: a pipeline saved without one (the canvas has no
        # settings editor) must not get a deadline nobody chose.
        assert settings.timeout is None
        assert settings.max_concurrent_executions == 40
        assert not hasattr(settings, "auto_start")

    def test_hydrates_a_stored_auto_start(self):
        # Rows written before auto_start was removed still carry it.
        settings = PipelineSettings.model_validate(
            {"auto_start": False, "retry_attempts": 1, "timeout": 900}
        )
        assert settings.retry_attempts == 1
        assert settings.timeout == 900


class TestPipelineConfiguration:
    def test_creation(self):
        config = PipelineConfiguration(nodes=[], edges=[])
        assert config.nodes == []
        assert config.edges == []
        assert isinstance(config.settings, PipelineSettings)
        assert config.variables is None


class TestVariableDefinition:
    def test_creation(self):
        var = VariableDefinition(name="quality", type=VariableType.STRING)
        assert var.name == "quality"
        assert var.default is None
        assert var.validations is None


class TestVariableValidations:
    def test_defaults(self):
        v = VariableValidations()
        assert v.min is None
        assert v.max is None
        assert v.enum is None
        assert v.pattern is None


class TestTriggerConfig:
    def test_defaults(self):
        trigger = TriggerConfig(trigger_type="eventbridge")
        assert trigger.max_concurrent_executions is None
        assert trigger.event_pattern is None
        assert trigger.schedule_expression is None


class TestPipeline:
    def test_creation_with_defaults(self):
        config = PipelineConfiguration(nodes=[], edges=[])
        pipeline = Pipeline(
            pipeline_id="p-001",
            tenant_id="t-001",
            name="Test Pipeline",
            description="A test",
            active=True,
            status=DeploymentStatus.DRAFT,
            configuration=config,
        )
        assert pipeline.current_version == 1
        assert pipeline.state_machine_arn is None
        assert pipeline.lambda_arns == {}
        assert pipeline.source_template_id is None

    def test_satellite_fields_default_to_none(self):
        config = PipelineConfiguration(nodes=[], edges=[])
        pipeline = Pipeline(
            pipeline_id="p-002",
            tenant_id="t-001",
            name="Primary Pipeline",
            description="Runs in primary region",
            active=True,
            status=DeploymentStatus.DRAFT,
            configuration=config,
        )
        assert pipeline.execution_region is None
        assert pipeline.execution_account_id is None
        assert pipeline.satellite_id is None

    def test_satellite_fields_set_explicitly(self):
        config = PipelineConfiguration(nodes=[], edges=[])
        pipeline = Pipeline(
            pipeline_id="p-003",
            tenant_id="t-001",
            name="Satellite Pipeline",
            description="Runs in satellite",
            active=True,
            status=DeploymentStatus.DRAFT,
            configuration=config,
            execution_region="eu-west-1",
            execution_account_id="222222222222",
            satellite_id="sat-abc123",
        )
        assert pipeline.execution_region == "eu-west-1"
        assert pipeline.execution_account_id == "222222222222"
        assert pipeline.satellite_id == "sat-abc123"


class TestExecution:
    def test_creation_with_defaults(self):
        execution = Execution(
            execution_id="exec-001",
            tenant_id="t-001",
            pipeline_id="p-001",
            pipeline_name="Test",
        )
        assert execution.status == ExecutionStatus.RUNNING
        assert execution.start_time == ""
        assert execution.end_time is None
        assert execution.duration_seconds is None
        assert execution.error_type is None
