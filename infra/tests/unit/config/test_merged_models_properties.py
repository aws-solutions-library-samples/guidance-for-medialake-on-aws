"""Property-based tests for merged configuration models.

Tests the correctness properties of the merged configuration models,
including serialization round trip and numeric bounds validation.

"""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from config.models.merged_models import (
    AgentConfig,
    AgentsSection,
    ApiSection,
    AuditSection,
    CloudFrontConfig,
    DeploymentSection,
    DynamoDBConfig,
    InfrastructureSection,
    LambdaConfig,
    MergedConfig,
    OpenSearchConfig,
    PipelineConfig,
    PipelinesSection,
    S3Config,
)
from config.models.yaml_models import CognitoConfig, CognitoInitialUser

# =============================================================================
# Strategies for generating test data
# =============================================================================

# Valid resource prefixes (2-10 lowercase letters)
resource_prefix_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz"),
    min_size=2,
    max_size=10,
)

# Valid long prefixes (2-20 lowercase letters with trailing hyphen)
resource_prefix_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz"),
    min_size=2,
    max_size=19,
).map(lambda x: f"{x}-")

# Valid environment names (1-4 lowercase letters)
environment_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz"),
    min_size=1,
    max_size=4,
)

# OpenSearch data_node_count (1-80)
node_count_strategy = st.integers(min_value=1, max_value=80)

# OpenSearch volume size (10-16384)
volume_size_strategy = st.integers(min_value=10, max_value=16384)

# Lambda memory (128-10240)
lambda_memory_strategy = st.integers(min_value=128, max_value=10240)

# Lambda timeout (1-900)
lambda_timeout_strategy = st.integers(min_value=1, max_value=900)

# Audit retention (0-2555)
audit_retention_strategy = st.integers(min_value=0, max_value=2555)

# Pipeline batch size (1+)
batch_size_strategy = st.integers(min_value=1, max_value=10000)

# Pipeline parallelism (1+)
parallelism_strategy = st.integers(min_value=1, max_value=100)

# Pipeline timeout (1+)
pipeline_timeout_strategy = st.integers(min_value=1, max_value=86400)

# Model version
model_version_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789.-"),
    min_size=1,
    max_size=20,
).filter(lambda x: x.strip())

# Confidence threshold (0-1)
confidence_threshold_strategy = st.floats(min_value=0.0, max_value=1.0, allow_nan=False)

# Agent timeout (1+)
agent_timeout_strategy = st.integers(min_value=1, max_value=3600)

# CloudFront TTL (0+)
ttl_strategy = st.integers(min_value=0, max_value=86400)

# S3 expiration days (0+)
expiration_days_strategy = st.integers(min_value=0, max_value=3650)


def create_valid_cognito_config() -> CognitoConfig:
    """Create a valid CognitoConfig instance."""
    return CognitoConfig(
        initial_user=CognitoInitialUser(
            first_name="Test",
            last_name="User",
            email="test@example.com",
        )
    )


@st.composite
def valid_merged_config_strategy(draw):
    """Generate valid MergedConfig instances."""
    return MergedConfig(
        deployment=DeploymentSection(
            resource_prefix=draw(resource_prefix_strategy),
            environment=draw(environment_strategy),
            enable_encryption=draw(st.booleans()),
            enable_versioning=draw(st.booleans()),
            enable_cloudtrail=draw(st.booleans()),
        ),
        infrastructure=InfrastructureSection(
            opensearch=OpenSearchConfig(
                engine_version=draw(st.sampled_from(["2.11", "2.19", "3.1", "3.3"])),
                data_node_count=draw(node_count_strategy),
                data_node_type=draw(
                    st.sampled_from(
                        [
                            "t3.small.search",
                            "t3.medium.search",
                            "m5.large.search",
                        ]
                    )
                ),
                volume_size_gb=draw(volume_size_strategy),
            ),
            lambda_config=LambdaConfig(
                default_memory_mb=draw(lambda_memory_strategy),
                default_timeout_seconds=draw(lambda_timeout_strategy),
                long_running_timeout_seconds=draw(lambda_timeout_strategy),
                api_timeout_seconds=draw(lambda_timeout_strategy),
                background_memory_mb=draw(lambda_memory_strategy),
                background_timeout_seconds=draw(lambda_timeout_strategy),
                log_level=draw(st.sampled_from(["DEBUG", "INFO", "WARNING", "ERROR"])),
                log_retention_days=draw(st.integers(min_value=1, max_value=2555)),
                debug_mode=draw(st.booleans()),
                enable_tracing=draw(st.booleans()),
                metrics_namespace=draw(
                    st.text(
                        alphabet=st.sampled_from(
                            "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
                        ),
                        min_size=1,
                        max_size=20,
                    )
                ),
            ),
            cloudfront=CloudFrontConfig(
                price_class=draw(
                    st.sampled_from(["PriceClass_100", "PriceClass_200", "PriceClass_All"])
                ),
                default_ttl_seconds=draw(ttl_strategy),
                min_ttl_seconds=draw(ttl_strategy),
                max_ttl_seconds=draw(ttl_strategy),
            ),
            s3=S3Config(
                default_expiration_days=draw(expiration_days_strategy),
                logs_expiration_days=draw(expiration_days_strategy),
            ),
            dynamodb=DynamoDBConfig(),
        ),
        audit=AuditSection(
            cloudtrail_retention_days=draw(audit_retention_strategy),
            cloudwatch_logs_retention_days=draw(audit_retention_strategy),
            s3_access_logs_retention_days=draw(audit_retention_strategy),
        ),
        pipelines=PipelinesSection(
            ingestion=PipelineConfig(
                batch_size=draw(batch_size_strategy),
                parallelism=draw(parallelism_strategy),
                timeout_seconds=draw(pipeline_timeout_strategy),
            ),
            processing=PipelineConfig(
                batch_size=draw(batch_size_strategy),
                parallelism=draw(parallelism_strategy),
                timeout_seconds=draw(pipeline_timeout_strategy),
            ),
        ),
        agents=AgentsSection(
            metadata_extraction=AgentConfig(
                model_version=draw(model_version_strategy),
                confidence_threshold=draw(st.one_of(st.none(), confidence_threshold_strategy)),
                timeout_seconds=draw(st.one_of(st.none(), agent_timeout_strategy)),
            ),
            analysis=AgentConfig(
                model_version=draw(model_version_strategy),
                confidence_threshold=draw(st.one_of(st.none(), confidence_threshold_strategy)),
                timeout_seconds=draw(st.one_of(st.none(), agent_timeout_strategy)),
            ),
        ),
        cognito=create_valid_cognito_config(),
    )


# =============================================================================
# Configuration Serialization Round Trip
# =============================================================================


class TestSerializationRoundTrip:
    """Configuration Serialization Round Trip.

    For any valid MergedConfig object, serializing to JSON and deserializing
    back SHALL produce an equivalent object with all field types preserved.

    **Configuration Serialization Round Trip**
    """

    @settings(max_examples=100)
    @given(config=valid_merged_config_strategy())
    def test_json_round_trip_preserves_equality(self, config: MergedConfig):
        """Serializing to JSON and back produces equivalent object."""
        # Serialize to JSON
        json_str = config.model_dump_json()

        # Deserialize back
        restored = MergedConfig.model_validate_json(json_str)

        # Should be equal
        assert config == restored

    @settings(max_examples=100)
    @given(config=valid_merged_config_strategy())
    def test_json_round_trip_preserves_types(self, config: MergedConfig):
        """Serializing to JSON and back preserves all field types."""
        json_str = config.model_dump_json()
        restored = MergedConfig.model_validate_json(json_str)

        # Check deployment types
        assert isinstance(restored.deployment.name, str)
        assert isinstance(restored.deployment.enable_encryption, bool)

        # Check infrastructure types
        assert isinstance(restored.infrastructure.opensearch.data_node_count, int)
        assert isinstance(restored.infrastructure.opensearch.volume_size_gb, int)
        assert isinstance(restored.infrastructure.lambda_config.default_memory_mb, int)

        # Check audit types
        assert isinstance(restored.audit.cloudtrail_retention_days, int)

        # Check pipeline types
        assert isinstance(restored.pipelines.ingestion.batch_size, int)

        # Check agent types
        assert isinstance(restored.agents.metadata_extraction.model_version, str)
        if restored.agents.metadata_extraction.confidence_threshold is not None:
            assert isinstance(restored.agents.metadata_extraction.confidence_threshold, float)

    @settings(max_examples=100)
    @given(config=valid_merged_config_strategy())
    def test_dict_round_trip_preserves_equality(self, config: MergedConfig):
        """Serializing to dict and back produces equivalent object."""
        # Serialize to dict (with aliases for proper JSON field names)
        config_dict = config.model_dump(by_alias=True)

        # Deserialize back
        restored = MergedConfig.model_validate(config_dict)

        # Should be equal
        assert config == restored

    def test_invalid_json_raises_error(self):
        """Deserializing invalid JSON raises descriptive error."""
        with pytest.raises(ValidationError):
            MergedConfig.model_validate_json('{"invalid": "json"')

    def test_missing_required_field_raises_error(self):
        """Deserializing JSON with missing required field raises error."""
        incomplete_json = '{"deployment": {}}'
        with pytest.raises(ValidationError):
            MergedConfig.model_validate_json(incomplete_json)

    def test_retired_deployment_name_is_rejected(self):
        """The unused deployment ``name`` field is gone; like any unknown key it fails."""
        with pytest.raises(ValidationError, match="name"):
            DeploymentSection(name="medialake", resource_prefix="ml", environment="dev")

    def test_opensearch_domain_name_over_28_chars_is_rejected(self):
        """``{prefix}-{env}-search`` must fit OpenSearch's 28-character domain limit."""
        ok = DeploymentSection(resource_prefix="a" * 10, environment="b" * 10)
        assert len(f"{ok.resource_prefix}-{ok.environment}-search") == 28
        with pytest.raises(ValidationError, match="OpenSearch domain name"):
            DeploymentSection(resource_prefix="a" * 10, environment="b" * 11)


# =============================================================================
# Numeric Bounds Validation
# =============================================================================


class TestNumericBoundsValidation:
    """Numeric Bounds Validation.

    For any numeric configuration field with specified bounds, the
    Config_Manager SHALL accept values within bounds and reject values
    outside bounds with an error specifying the valid range.

    **Numeric Bounds Validation**
    """

    # OpenSearch data_node_count bounds (1-80)
    @settings(max_examples=100)
    @given(node_count=st.integers(min_value=1, max_value=80))
    def test_valid_node_count_accepted(self, node_count: int):
        """Node count within bounds (1-80) is accepted."""
        config = OpenSearchConfig(
            data_node_count=node_count,
            volume_size_gb=100,
        )
        assert config.data_node_count == node_count

    @settings(max_examples=50)
    @given(node_count=st.integers(max_value=0))
    def test_node_count_below_minimum_rejected(self, node_count: int):
        """Node count below minimum (1) is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            OpenSearchConfig(data_node_count=node_count, volume_size_gb=100)
        assert "greater than or equal to 1" in str(exc_info.value)

    @settings(max_examples=50)
    @given(node_count=st.integers(min_value=81, max_value=1000))
    def test_node_count_above_maximum_rejected(self, node_count: int):
        """Node count above maximum (80) is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            OpenSearchConfig(data_node_count=node_count, volume_size_gb=100)
        assert "less than or equal to 80" in str(exc_info.value)

    # Lambda default_memory_mb bounds (128-10240)
    @settings(max_examples=100)
    @given(memory_mb=st.integers(min_value=128, max_value=10240))
    def test_valid_lambda_memory_accepted(self, memory_mb: int):
        """Lambda memory within bounds (128-10240) is accepted."""
        config = LambdaConfig(
            default_memory_mb=memory_mb,
            default_timeout_seconds=60,
            long_running_timeout_seconds=300,
            api_timeout_seconds=30,
            background_memory_mb=1024,
            background_timeout_seconds=300,
        )
        assert config.default_memory_mb == memory_mb

    @settings(max_examples=50)
    @given(memory_mb=st.integers(max_value=127))
    def test_lambda_memory_below_minimum_rejected(self, memory_mb: int):
        """Lambda memory below minimum (128) is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            LambdaConfig(
                default_memory_mb=memory_mb,
                default_timeout_seconds=60,
                long_running_timeout_seconds=300,
                api_timeout_seconds=30,
                background_memory_mb=1024,
                background_timeout_seconds=300,
            )
        assert "greater than or equal to 128" in str(exc_info.value)

    @settings(max_examples=50)
    @given(memory_mb=st.integers(min_value=10241, max_value=20000))
    def test_lambda_memory_above_maximum_rejected(self, memory_mb: int):
        """Lambda memory above maximum (10240) is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            LambdaConfig(
                default_memory_mb=memory_mb,
                default_timeout_seconds=60,
                long_running_timeout_seconds=300,
                api_timeout_seconds=30,
                background_memory_mb=1024,
                background_timeout_seconds=300,
            )
        assert "less than or equal to 10240" in str(exc_info.value)

    # Lambda default_timeout_seconds bounds (1-900)
    @settings(max_examples=100)
    @given(timeout=st.integers(min_value=1, max_value=900))
    def test_valid_lambda_timeout_accepted(self, timeout: int):
        """Lambda timeout within bounds (1-900) is accepted."""
        config = LambdaConfig(
            default_memory_mb=256,
            default_timeout_seconds=timeout,
            long_running_timeout_seconds=300,
            api_timeout_seconds=30,
            background_memory_mb=1024,
            background_timeout_seconds=300,
        )
        assert config.default_timeout_seconds == timeout

    @settings(max_examples=50)
    @given(timeout=st.integers(max_value=0))
    def test_lambda_timeout_below_minimum_rejected(self, timeout: int):
        """Lambda timeout below minimum (1) is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            LambdaConfig(
                default_memory_mb=256,
                default_timeout_seconds=timeout,
                long_running_timeout_seconds=300,
                api_timeout_seconds=30,
                background_memory_mb=1024,
                background_timeout_seconds=300,
            )
        assert "greater than or equal to 1" in str(exc_info.value)

    @settings(max_examples=50)
    @given(timeout=st.integers(min_value=901, max_value=2000))
    def test_lambda_timeout_above_maximum_rejected(self, timeout: int):
        """Lambda timeout above maximum (900) is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            LambdaConfig(
                default_memory_mb=256,
                default_timeout_seconds=timeout,
                long_running_timeout_seconds=300,
                api_timeout_seconds=30,
                background_memory_mb=1024,
                background_timeout_seconds=300,
            )
        assert "less than or equal to 900" in str(exc_info.value)

    # Agent confidence_threshold bounds (0-1)
    @settings(max_examples=100)
    @given(threshold=st.floats(min_value=0.0, max_value=1.0, allow_nan=False))
    def test_valid_confidence_threshold_accepted(self, threshold: float):
        """Confidence threshold within bounds (0-1) is accepted."""
        config = AgentConfig(
            model_version="v1.0",
            confidence_threshold=threshold,
        )
        assert config.confidence_threshold == threshold

    @settings(max_examples=50)
    @given(threshold=st.floats(max_value=-0.01, allow_nan=False, allow_infinity=False))
    def test_confidence_threshold_below_minimum_rejected(self, threshold: float):
        """Confidence threshold below minimum (0) is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            AgentConfig(model_version="v1.0", confidence_threshold=threshold)
        assert "greater than or equal to 0" in str(exc_info.value)

    @settings(max_examples=50)
    @given(threshold=st.floats(min_value=1.01, max_value=10.0, allow_nan=False))
    def test_confidence_threshold_above_maximum_rejected(self, threshold: float):
        """Confidence threshold above maximum (1) is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            AgentConfig(model_version="v1.0", confidence_threshold=threshold)
        assert "less than or equal to 1" in str(exc_info.value)

    # Audit retention bounds (0-2555)
    @settings(max_examples=100)
    @given(retention=st.integers(min_value=0, max_value=2555))
    def test_valid_audit_retention_accepted(self, retention: int):
        """Audit retention within bounds (0-2555) is accepted."""
        config = AuditSection(
            cloudtrail_retention_days=retention,
            cloudwatch_logs_retention_days=retention,
            s3_access_logs_retention_days=retention,
        )
        assert config.cloudtrail_retention_days == retention


# =============================================================================
# STRICT Mode Tests
# =============================================================================


class TestStrictMode:
    """Test that STRICT mode (extra='forbid') is enforced."""

    def test_extra_fields_rejected_in_deployment(self):
        """Extra fields in DeploymentSection are rejected."""
        with pytest.raises(ValidationError) as exc_info:
            DeploymentSection(
                name="test",
                resource_prefix="ml",
                environment="dev",
                unknown_field="value",  # type: ignore[call-arg]
            )
        assert "extra" in str(exc_info.value).lower()

    def test_extra_fields_rejected_in_merged_config(self):
        """Extra fields in MergedConfig are rejected."""
        valid_config = {
            "deployment": {
                "name": "test",
                "resource_prefix": "medialake",
                "environment": "dev",
            },
            "infrastructure": {
                "opensearch": {"data_node_count": 2, "volume_size_gb": 100},
                "lambda": {
                    "default_memory_mb": 256,
                    "default_timeout_seconds": 60,
                    "long_running_timeout_seconds": 300,
                    "api_timeout_seconds": 30,
                    "background_memory_mb": 1024,
                    "background_timeout_seconds": 300,
                    "log_level": "INFO",
                    "log_retention_days": 30,
                    "debug_mode": False,
                    "enable_tracing": True,
                    "metrics_namespace": "MediaLake",
                },
                "cloudfront": {
                    "price_class": "PriceClass_100",
                    "default_ttl_seconds": 86400,
                    "min_ttl_seconds": 0,
                    "max_ttl_seconds": 31536000,
                },
                "s3": {
                    "default_expiration_days": 365,
                    "logs_expiration_days": 90,
                },
                "dynamodb": {},
            },
            "audit": {
                "cloudtrail_retention_days": 90,
                "cloudwatch_logs_retention_days": 30,
                "s3_access_logs_retention_days": 90,
            },
            "pipelines": {
                "ingestion": {"batch_size": 100, "parallelism": 4, "timeout_seconds": 300},
                "processing": {"batch_size": 50, "parallelism": 2, "timeout_seconds": 600},
            },
            "agents": {
                "metadata_extraction": {"model_version": "v1.0"},
                "analysis": {"model_version": "v1.0"},
            },
            "cognito": {
                "initial_user": {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": "test@example.com",
                }
            },
            "extra_field": "should_fail",  # Extra field
        }
        with pytest.raises(ValidationError) as exc_info:
            MergedConfig.model_validate(valid_config)
        assert "extra" in str(exc_info.value).lower()


# =============================================================================
# Step log retention
# =============================================================================


class TestStepLogRetentionDays:
    """``pipelines.step_log_retention_days`` is validated at synth, not deploy.

    CloudWatch Logs accepts only a fixed set of retention periods. Catching a
    bad value here turns a mid-deploy ``InvalidParameterException`` from the
    provisioner into a config error the operator sees before anything ships.
    """

    def _section(self, **overrides):
        base = {
            "ingestion": {"batch_size": 100, "parallelism": 4, "timeout_seconds": 300},
            "processing": {"batch_size": 50, "parallelism": 2, "timeout_seconds": 600},
        }
        base.update(overrides)
        return PipelinesSection.model_validate(base)

    def test_defaults_when_absent(self):
        assert self._section().step_log_retention_days == 30

    @pytest.mark.parametrize("days", [1, 7, 30, 90, 365, 3653])
    def test_accepts_cloudwatch_values(self, days):
        assert self._section(step_log_retention_days=days).step_log_retention_days == days

    def test_zero_means_never_expire(self):
        """0 is a legitimate choice — leave the log groups unbounded."""
        assert self._section(step_log_retention_days=0).step_log_retention_days == 0

    @pytest.mark.parametrize("days", [2, 45, 100, 1000])
    def test_rejects_values_cloudwatch_would_refuse(self, days):
        with pytest.raises(ValidationError) as exc_info:
            self._section(step_log_retention_days=days)
        assert "CloudWatch retention" in str(exc_info.value)

    def test_rejects_negative(self):
        with pytest.raises(ValidationError):
            self._section(step_log_retention_days=-1)


class TestSfnLoggingEnabled:
    """``pipelines.sfn_logging_enabled`` is the deploy-path kill switch.

    Attaching a ``loggingConfiguration`` is the only part of pipeline
    provisioning that can fail ``CreateStateMachine`` itself, which would break
    every pipeline deploy rather than only observability. It is therefore a
    deployment-config switch, not a constant — and being a typed field means a
    typo in a config file is a synth error rather than a silently ignored key
    (the section is ``extra="forbid"``).
    """

    def _section(self, **overrides):
        base = {
            "ingestion": {"batch_size": 100, "parallelism": 4, "timeout_seconds": 300},
            "processing": {"batch_size": 50, "parallelism": 2, "timeout_seconds": 600},
        }
        base.update(overrides)
        return PipelinesSection.model_validate(base)

    def test_defaults_to_enabled(self):
        """Per-step lifecycle is the point of the feature, so on is the default."""
        assert self._section().sfn_logging_enabled is True

    def test_can_be_switched_off(self):
        assert self._section(sfn_logging_enabled=False).sfn_logging_enabled is False

    def test_a_misspelled_key_is_rejected_not_ignored(self):
        with pytest.raises(ValidationError):
            self._section(sfn_logging_enable=False)


class TestApiRateLimitingEnabled:
    """``api.rate_limiting_enabled`` is the request-metering switch, off by default.

    Metering is a capacity backstop against runaway callers rather than part of
    the security boundary, so an environment opts in once its traffic is
    understood. Being a typed field means a misspelled key is a synth error
    rather than a silently ignored setting (the section is ``extra="forbid"``),
    so an operator who intends to turn metering ON cannot be left thinking they
    did when they did not.
    """

    def test_defaults_to_disabled(self):
        assert ApiSection().rate_limiting_enabled is False

    def test_can_be_switched_on(self):
        assert ApiSection(rate_limiting_enabled=True).rate_limiting_enabled is True

    def test_a_misspelled_key_is_rejected_not_ignored(self):
        with pytest.raises(ValidationError):
            ApiSection.model_validate({"rate_limiting_enable": True})

    def test_a_non_boolean_is_rejected(self):
        with pytest.raises(ValidationError):
            ApiSection.model_validate({"rate_limiting_enabled": "sometimes"})

    def test_code_defaults_ship_it_disabled(self):
        from config.defaults import get_code_defaults

        assert get_code_defaults()["api"]["rate_limiting_enabled"] is False
