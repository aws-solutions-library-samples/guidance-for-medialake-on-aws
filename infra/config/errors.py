"""Custom exceptions for the configuration system.

This module defines the exception hierarchy for configuration-related errors.
All exceptions provide detailed error messages with field paths, expected values,
and suggested solutions to help users quickly identify and fix issues.

Exception Hierarchy:
    ConfigurationError (base)
    ├── YAMLParseError - YAML syntax errors with line numbers
    ├── ValidationError - Pydantic validation failures
    └── SourceNotFoundError - Missing configuration files/S3 objects
"""

from __future__ import annotations


class ConfigurationError(Exception):
    """Base exception for configuration errors.

    Provides structured error information including:
    - Field path where the error occurred
    - Expected format or valid values
    - Suggested solution

    Attributes:
        message: Human-readable error description
        field_path: Dot-notation path to the problematic field (e.g., "environments.dev.aws_region")
        expected: Description of expected format or valid values
        suggestion: Actionable suggestion to fix the error
    """

    def __init__(
        self,
        message: str,
        field_path: str | None = None,
        expected: str | None = None,
        suggestion: str | None = None,
    ) -> None:
        """Initialize ConfigurationError.

        Args:
            message: Human-readable error description
            field_path: Dot-notation path to the problematic field
            expected: Description of expected format or valid values
            suggestion: Actionable suggestion to fix the error
        """
        self.message = message
        self.field_path = field_path
        self.expected = expected
        self.suggestion = suggestion
        super().__init__(self.format_message())

    def format_message(self) -> str:
        """Format error message with all available details.

        Returns:
            Formatted multi-line error message
        """
        parts = [self.message]
        if self.field_path:
            parts.append(f"Field: {self.field_path}")
        if self.expected:
            parts.append(f"Expected: {self.expected}")
        if self.suggestion:
            parts.append(f"Solution: {self.suggestion}")
        return "\n".join(parts)


class YAMLParseError(ConfigurationError):
    """Error parsing YAML file.

    Raised when YAML syntax is invalid. Includes line number when available.

    Example:
        >>> raise YAMLParseError(
        ...     message="Invalid YAML syntax at line 15",
        ...     field_path="deploy-config.yaml",
        ...     expected="Valid YAML syntax",
        ...     suggestion="Check for missing colons, incorrect indentation, or unquoted special characters"
        ... )
    """

    def __init__(
        self,
        message: str,
        field_path: str | None = None,
        expected: str | None = None,
        suggestion: str | None = None,
        line_number: int | None = None,
    ) -> None:
        """Initialize YAMLParseError.

        Args:
            message: Human-readable error description
            field_path: Path to the YAML file
            expected: Description of expected format
            suggestion: Actionable suggestion to fix the error
            line_number: Line number where the error occurred
        """
        self.line_number = line_number
        if line_number is not None and "line" not in message.lower():
            message = f"{message} (line {line_number})"
        super().__init__(message, field_path, expected, suggestion)


class ValidationError(ConfigurationError):
    """Configuration validation error.

    Raised when configuration values fail Pydantic validation.
    Can contain multiple validation errors.

    Attributes:
        errors: List of individual validation error details
    """

    def __init__(
        self,
        message: str,
        field_path: str | None = None,
        expected: str | None = None,
        suggestion: str | None = None,
        errors: list[dict] | None = None,
    ) -> None:
        """Initialize ValidationError.

        Args:
            message: Human-readable error description
            field_path: Dot-notation path to the problematic field
            expected: Description of expected format or valid values
            suggestion: Actionable suggestion to fix the error
            errors: List of individual validation error details from Pydantic
        """
        self.errors = errors or []
        super().__init__(message, field_path, expected, suggestion)

    def format_message(self) -> str:
        """Format error message including all validation errors.

        Returns:
            Formatted multi-line error message with all errors
        """
        base_message = super().format_message()

        if not self.errors:
            return base_message

        error_lines = [base_message, "", "Validation errors:"]
        for error in self.errors:
            loc = ".".join(str(loc) for loc in error.get("loc", []))
            msg = error.get("msg", "Unknown error")
            error_lines.append(f"  - {loc}: {msg}")

        return "\n".join(error_lines)


class SourceNotFoundError(ConfigurationError):
    """Configuration source not found.

    Raised when a required configuration file or S3 object cannot be found.

    Example:
        >>> raise SourceNotFoundError(
        ...     message="Configuration file not found",
        ...     field_path="deploy-config.yaml",
        ...     expected="File to exist at project root",
        ...     suggestion="Create deploy-config.yaml with environment definitions"
        ... )
    """

    pass
