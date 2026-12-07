"""Configuration validation using Pydantic models.

This module provides the ConfigValidator class for validating
configuration data against Pydantic models with detailed error reporting.

Classes:
    ConfigValidator: Validate configuration against Pydantic models

Example:
    validator = ConfigValidator()

    # Validate deploy-config.yaml
    deploy_config = validator.validate_deploy_config(yaml_data)

    # Validate merged configuration
    merged_config = validator.validate_merged_config(merged_data)
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ValidationError as PydanticValidationError

from config.errors import ValidationError

if TYPE_CHECKING:
    from config.models.merged_models import MergedConfig
    from config.models.yaml_models import DeploymentConfigYAML


class ConfigValidator:
    """Validate configuration against Pydantic models.

    Provides validation methods for both deploy-config.yaml and
    merged configuration, with detailed error formatting.
    """

    def validate_deploy_config(self, data: dict[str, Any]) -> DeploymentConfigYAML:
        """Validate deploy-config.yaml structure.

        Args:
            data: Raw dictionary from YAML parsing

        Returns:
            Validated DeploymentConfigYAML instance

        Raises:
            ValidationError: If validation fails with detailed error messages
        """
        from config.models.yaml_models import DeploymentConfigYAML

        try:
            return DeploymentConfigYAML.model_validate(data)
        except PydanticValidationError as e:
            self.format_validation_errors(e)
            raise ValidationError(
                message="Deploy configuration validation failed",
                field_path="deploy-config.yaml",
                expected="Valid deployment configuration",
                suggestion="Check the error details below and fix the configuration",
                errors=[dict(err) for err in e.errors()],
            ) from e

    def validate_merged_config(self, data: dict[str, Any]) -> MergedConfig:
        """Validate final merged configuration.

        Args:
            data: Merged configuration dictionary

        Returns:
            Validated MergedConfig instance

        Raises:
            ValidationError: If validation fails with detailed error messages
        """
        from config.models.merged_models import MergedConfig

        try:
            return MergedConfig.model_validate(data)
        except PydanticValidationError as e:
            self.format_validation_errors(e)
            raise ValidationError(
                message="Merged configuration validation failed",
                field_path="merged-config",
                expected="Valid merged configuration with all required sections",
                suggestion="Ensure all required fields are present in base-config.json or environment overrides",
                errors=[dict(err) for err in e.errors()],
            ) from e

    def format_validation_errors(self, error: PydanticValidationError) -> list[str]:
        """Format validation errors with field paths and suggestions.

        Converts Pydantic validation errors into human-readable messages
        with field paths, expected values, and suggested solutions.

        Args:
            error: Pydantic ValidationError instance

        Returns:
            List of formatted error message strings
        """
        formatted_errors: list[str] = []

        for err in error.errors():
            # Build field path from location
            field_path = ".".join(str(loc) for loc in err.get("loc", []))

            # Get error type and message
            error_type = err.get("type", "unknown")
            message = err.get("msg", "Unknown error")

            # Build suggestion based on error type
            suggestion = self._get_suggestion_for_error(error_type, dict(err))

            # Format the error
            error_line = f"{field_path}: {message}"
            if suggestion:
                error_line += f" (Suggestion: {suggestion})"

            formatted_errors.append(error_line)

        return formatted_errors

    def _get_suggestion_for_error(self, error_type: str, error: dict[str, Any]) -> str:
        """Get a suggestion based on the error type.

        Args:
            error_type: Pydantic error type string
            error: Full error dictionary

        Returns:
            Suggestion string for fixing the error
        """
        suggestions = {
            "missing": "Add the required field to your configuration",
            "string_type": "Provide a string value",
            "int_type": "Provide an integer value",
            "bool_type": "Provide a boolean value (true/false)",
            "float_type": "Provide a numeric value",
            "dict_type": "Provide an object/dictionary value",
            "list_type": "Provide a list/array value",
            "value_error": "Check the value format and constraints",
            "extra_forbidden": "Remove the extra field - it is not allowed in STRICT mode",
            "greater_than_equal": f"Value must be >= {error.get('ctx', {}).get('ge', 'minimum')}",
            "less_than_equal": f"Value must be <= {error.get('ctx', {}).get('le', 'maximum')}",
            "string_pattern_mismatch": "Value must match the required pattern",
            "string_too_short": f"Value must be at least {error.get('ctx', {}).get('min_length', 1)} characters",
            "string_too_long": f"Value must be at most {error.get('ctx', {}).get('max_length', 'N')} characters",
        }

        return suggestions.get(error_type, "Check the field value and format")

    def validate_environment_exists(
        self,
        deploy_config: DeploymentConfigYAML,
        environment: str,
    ) -> None:
        """Validate that an environment exists in the deploy config.

        Args:
            deploy_config: Validated deployment configuration
            environment: Environment name to check

        Raises:
            ValidationError: If environment doesn't exist
        """
        if environment not in deploy_config.environments:
            available = ", ".join(sorted(deploy_config.environments.keys()))
            raise ValidationError(
                message=f"Environment '{environment}' not found",
                field_path="environments",
                expected=f"One of: {available}",
                suggestion=f"Add '{environment}' to deploy-config.yaml or use an existing environment",
            )

    def collect_all_errors(
        self,
        data: dict[str, Any],
        model_type: str = "merged",
    ) -> list[dict[str, Any]]:
        """Collect all validation errors without raising.

        Useful for reporting multiple errors at once.

        Args:
            data: Configuration data to validate
            model_type: Type of model to validate against ("deploy" or "merged")

        Returns:
            List of error dictionaries, empty if validation passes
        """
        try:
            if model_type == "deploy":
                self.validate_deploy_config(data)
            else:
                self.validate_merged_config(data)
            return []
        except ValidationError as e:
            return e.errors
