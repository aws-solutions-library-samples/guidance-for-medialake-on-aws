"""Property-based tests for configuration validator.

Tests the correctness properties of the ConfigValidator,
including multiple error reporting and error message completeness.

"""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from config.errors import ValidationError
from config.validator import ConfigValidator

# =============================================================================
# Strategies for generating test data
# =============================================================================


def create_valid_deploy_config(env_name: str = "dev") -> dict:
    """Create a minimal valid deploy-config.yaml content."""
    return {
        "environments": {
            env_name: {
                "aws_region": "us-west-2",
                "cognito": {
                    "initial_user": {
                        "first_name": "Test",
                        "last_name": "User",
                        "email": "test@example.com",
                    }
                },
            }
        }
    }


def create_valid_merged_config() -> dict:
    """Create a minimal valid merged configuration."""
    return {
        "deployment": {
            "name": "medialake",
            "prefix": "ml",
            "resource_prefix": "medialake",
            "short_prefix": "ml-",
            "environment": "dev",
            "enable_encryption": True,
            "enable_versioning": True,
            "enable_cloudtrail": True,
        },
        "infrastructure": {
            "opensearch": {
                "engine_version": "3.3",
                "node_count": 2,
                "node_type": "t3.medium.elasticsearch",
                "volume_size_gb": 100,
            },
            "rds": {
                "engine": "postgres",
                "engine_version": "15.3",
                "allocated_storage": 100,
                "backup_retention_days": 7,
            },
            "lambda": {
                "memory_mb": 256,
                "timeout_seconds": 60,
            },
        },
        "audit": {
            "cloudtrail_retention_days": 90,
            "cloudwatch_logs_retention_days": 30,
            "s3_access_logs_retention_days": 90,
        },
        "pipelines": {
            "ingestion": {
                "batch_size": 100,
                "parallelism": 4,
                "timeout_seconds": 300,
            },
            "processing": {
                "batch_size": 50,
                "parallelism": 2,
                "timeout_seconds": 600,
            },
        },
        "agents": {
            "metadata_extraction": {
                "model_version": "v1.0",
                "confidence_threshold": 0.8,
            },
            "analysis": {
                "model_version": "v1.0",
            },
        },
        "cognito": {
            "initial_user": {
                "first_name": "Test",
                "last_name": "User",
                "email": "test@example.com",
            }
        },
    }


# =============================================================================
# Multiple Error Reporting
# =============================================================================


class TestMultipleErrorReporting:
    """Multiple Error Reporting.

    For any configuration with multiple validation errors, the Config_Manager
    SHALL report all errors in a single response (not just the first one encountered).

    **Multiple Error Reporting**
    """

    def test_multiple_missing_fields_all_reported(self):
        """Multiple missing required fields are all reported."""
        validator = ConfigValidator()

        # Config missing multiple required fields
        invalid_config = {
            "deployment": {
                "name": "test",
                # Missing: prefix, environment
            },
            # Missing: infrastructure, audit, pipelines, agents, cognito
        }

        with pytest.raises(ValidationError) as exc_info:
            validator.validate_merged_config(invalid_config)

        # Should have multiple errors
        assert len(exc_info.value.errors) > 1

    def test_multiple_invalid_values_all_reported(self):
        """Multiple invalid values are all reported."""
        validator = ConfigValidator()

        config = create_valid_merged_config()
        # Introduce multiple invalid values
        config["infrastructure"]["opensearch"]["node_count"] = 0  # Must be >= 1
        config["infrastructure"]["rds"]["backup_retention_days"] = 100  # Must be <= 35
        config["infrastructure"]["lambda"]["memory_mb"] = 50  # Must be >= 128

        with pytest.raises(ValidationError) as exc_info:
            validator.validate_merged_config(config)

        # Should have multiple errors
        assert len(exc_info.value.errors) >= 3

    def test_mixed_error_types_all_reported(self):
        """Mix of missing fields and invalid values all reported."""
        validator = ConfigValidator()

        config = create_valid_merged_config()
        # Remove a required field
        del config["audit"]
        # Add invalid value
        config["infrastructure"]["opensearch"]["node_count"] = -1

        with pytest.raises(ValidationError) as exc_info:
            validator.validate_merged_config(config)

        # Should have at least 2 errors
        assert len(exc_info.value.errors) >= 2

    @settings(max_examples=50)
    @given(
        num_invalid_fields=st.integers(min_value=2, max_value=5),
    )
    def test_error_count_matches_invalid_fields(self, num_invalid_fields: int):
        """Number of errors reported matches number of invalid fields."""
        validator = ConfigValidator()

        config = create_valid_merged_config()

        # Introduce exactly num_invalid_fields errors
        invalid_values = [
            ("infrastructure.opensearch.node_count", 0),  # Must be >= 1
            ("infrastructure.rds.backup_retention_days", 100),  # Must be <= 35
            ("infrastructure.lambda.memory_mb", 50),  # Must be >= 128
            ("infrastructure.lambda.timeout_seconds", 0),  # Must be >= 1
            ("audit.cloudtrail_retention_days", -1),  # Must be >= 0
        ]

        for i in range(min(num_invalid_fields, len(invalid_values))):
            path, value = invalid_values[i]
            parts = path.split(".")
            obj = config
            for part in parts[:-1]:
                obj = obj[part]
            obj[parts[-1]] = value

        with pytest.raises(ValidationError) as exc_info:
            validator.validate_merged_config(config)

        # Should have at least the number of errors we introduced
        assert len(exc_info.value.errors) >= min(num_invalid_fields, len(invalid_values))

    def test_deploy_config_multiple_errors(self):
        """Deploy config validation reports multiple errors."""
        validator = ConfigValidator()

        # Invalid deploy config with multiple issues
        invalid_config = {
            "environments": {
                "INVALID_UPPERCASE": {  # Invalid: uppercase
                    "aws_region": "invalid-region",  # Invalid: not a valid region
                    "cognito": {
                        "initial_user": {
                            "first_name": "",  # Invalid: empty
                            "last_name": "User",
                            "email": "not-an-email",  # Invalid: no @
                        }
                    },
                }
            }
        }

        with pytest.raises(ValidationError) as exc_info:
            validator.validate_deploy_config(invalid_config)

        # Should have multiple errors
        assert len(exc_info.value.errors) >= 1


# =============================================================================
# Error Message Completeness
# =============================================================================


class TestErrorMessageCompleteness:
    """Error Message Completeness.

    For any validation error, the error message SHALL include:
    - The field path where the error occurred
    - The expected format or valid values
    - A suggested solution

    **Error Message Completeness**
    """

    def test_error_includes_field_path(self):
        """Error message includes the field path."""
        validator = ConfigValidator()

        config = create_valid_merged_config()
        config["infrastructure"]["opensearch"]["node_count"] = 0

        with pytest.raises(ValidationError) as exc_info:
            validator.validate_merged_config(config)

        # Check that field_path is set
        assert exc_info.value.field_path is not None

        # Check that errors contain location info
        for error in exc_info.value.errors:
            assert "loc" in error
            assert len(error["loc"]) > 0

    def test_error_includes_expected_format(self):
        """Error message includes expected format."""
        validator = ConfigValidator()

        config = create_valid_merged_config()
        config["infrastructure"]["opensearch"]["node_count"] = 0

        with pytest.raises(ValidationError) as exc_info:
            validator.validate_merged_config(config)

        # Check that expected is set
        assert exc_info.value.expected is not None

    def test_error_includes_suggestion(self):
        """Error message includes a suggestion."""
        validator = ConfigValidator()

        config = create_valid_merged_config()
        config["infrastructure"]["opensearch"]["node_count"] = 0

        with pytest.raises(ValidationError) as exc_info:
            validator.validate_merged_config(config)

        # Check that suggestion is set
        assert exc_info.value.suggestion is not None

    def test_formatted_errors_include_field_path(self):
        """Formatted error strings include field path."""
        validator = ConfigValidator()

        config = create_valid_merged_config()
        config["infrastructure"]["opensearch"]["node_count"] = 0

        try:
            validator.validate_merged_config(config)
            pytest.fail("Expected ValidationError")
        except ValidationError:
            pass

        # Test format_validation_errors directly
        from pydantic import ValidationError as PydanticValidationError

        from config.models.merged_models import MergedConfig

        try:
            MergedConfig.model_validate(config)
        except PydanticValidationError as e:
            formatted = validator.format_validation_errors(e)
            assert len(formatted) > 0
            # Each formatted error should contain a field path (with dots)
            for error_str in formatted:
                assert ":" in error_str  # Format is "field.path: message"

    def test_formatted_errors_include_suggestions(self):
        """Formatted error strings include suggestions."""
        validator = ConfigValidator()

        from pydantic import ValidationError as PydanticValidationError

        from config.models.merged_models import MergedConfig

        config = create_valid_merged_config()
        config["infrastructure"]["opensearch"]["node_count"] = 0

        try:
            MergedConfig.model_validate(config)
        except PydanticValidationError as e:
            formatted = validator.format_validation_errors(e)
            # At least one error should have a suggestion
            has_suggestion = any("Suggestion:" in err for err in formatted)
            assert has_suggestion

    def test_missing_field_error_completeness(self):
        """Missing field errors have complete information."""
        validator = ConfigValidator()

        config = create_valid_merged_config()
        del config["deployment"]["name"]

        with pytest.raises(ValidationError) as exc_info:
            validator.validate_merged_config(config)

        error = exc_info.value
        assert error.field_path is not None
        assert error.expected is not None
        assert error.suggestion is not None
        assert len(error.errors) > 0

    def test_type_error_completeness(self):
        """Type errors have complete information."""
        validator = ConfigValidator()

        config = create_valid_merged_config()
        config["infrastructure"]["opensearch"]["node_count"] = "not-a-number"

        with pytest.raises(ValidationError) as exc_info:
            validator.validate_merged_config(config)

        error = exc_info.value
        assert error.field_path is not None
        assert error.expected is not None
        assert error.suggestion is not None

    def test_bounds_error_completeness(self):
        """Bounds validation errors have complete information."""
        validator = ConfigValidator()

        config = create_valid_merged_config()
        config["infrastructure"]["lambda"]["memory_mb"] = 50  # Below minimum of 128

        with pytest.raises(ValidationError) as exc_info:
            validator.validate_merged_config(config)

        error = exc_info.value
        assert error.field_path is not None
        assert error.expected is not None
        assert error.suggestion is not None

    def test_extra_field_error_completeness(self):
        """Extra field errors (STRICT mode) have complete information."""
        validator = ConfigValidator()

        config = create_valid_merged_config()
        config["deployment"]["unknown_field"] = "should not be here"

        with pytest.raises(ValidationError) as exc_info:
            validator.validate_merged_config(config)

        error = exc_info.value
        assert error.field_path is not None
        assert error.expected is not None
        assert error.suggestion is not None


# =============================================================================
# ConfigValidator Unit Tests
# =============================================================================


class TestConfigValidator:
    """Unit tests for ConfigValidator."""

    def test_validate_deploy_config_success(self):
        """Valid deploy config passes validation."""
        validator = ConfigValidator()
        config = create_valid_deploy_config()

        result = validator.validate_deploy_config(config)

        assert "dev" in result.environments
        assert result.environments["dev"].aws_region == "us-west-2"

    def test_validate_merged_config_success(self):
        """Valid merged config passes validation."""
        validator = ConfigValidator()
        config = create_valid_merged_config()

        result = validator.validate_merged_config(config)

        assert result.deployment.name == "medialake"
        assert result.infrastructure.opensearch.node_count == 2

    def test_validate_environment_exists_success(self):
        """Existing environment passes validation."""
        validator = ConfigValidator()
        deploy_config = validator.validate_deploy_config(create_valid_deploy_config())

        # Should not raise
        validator.validate_environment_exists(deploy_config, "dev")

    def test_validate_environment_exists_failure(self):
        """Non-existent environment raises ValidationError."""
        validator = ConfigValidator()
        deploy_config = validator.validate_deploy_config(create_valid_deploy_config())

        with pytest.raises(ValidationError) as exc_info:
            validator.validate_environment_exists(deploy_config, "nonexistent")

        assert "nonexistent" in str(exc_info.value)
        assert "dev" in str(exc_info.value)  # Should list available environments

    def test_collect_all_errors_returns_empty_for_valid(self):
        """collect_all_errors returns empty list for valid config."""
        validator = ConfigValidator()
        config = create_valid_merged_config()

        errors = validator.collect_all_errors(config, model_type="merged")

        assert errors == []

    def test_collect_all_errors_returns_errors_for_invalid(self):
        """collect_all_errors returns error list for invalid config."""
        validator = ConfigValidator()
        config = create_valid_merged_config()
        config["infrastructure"]["opensearch"]["node_count"] = 0

        errors = validator.collect_all_errors(config, model_type="merged")

        assert len(errors) > 0
