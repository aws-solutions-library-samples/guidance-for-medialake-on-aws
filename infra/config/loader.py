"""Configuration loading from various sources.

This module provides the ConfigSource abstraction and implementations
for loading configuration from local filesystem and S3.

Classes:
    ConfigSource: Abstract base class for configuration sources
    LocalConfigSource: Load configuration from local filesystem
    S3ConfigSource: Load configuration from S3 bucket
    ConfigLoader: Main orchestrator for loading configuration

Example:
    # Local mode
    loader = ConfigLoader(project_root=Path.cwd())
    deploy_config = loader.load_deploy_config()

    # Load environment config (auto-selects source based on config_bucket)
    env_config = loader.load_environment_config("dev", config_bucket=None)
"""

from __future__ import annotations

import glob
import json
import os
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from config.errors import ConfigurationError, SourceNotFoundError, YAMLParseError

if TYPE_CHECKING:
    from config.models.yaml_models import DeploymentConfigYAML


class ConfigSource(ABC):
    """Abstract base class for configuration sources.

    Defines the interface for loading configuration from various sources
    (local filesystem, S3, etc.).
    """

    @abstractmethod
    def load(self, path: str) -> dict[str, Any]:
        """Load configuration from the source.

        Args:
            path: Path to the configuration file/object

        Returns:
            Configuration dictionary

        Raises:
            SourceNotFoundError: If the configuration doesn't exist
            YAMLParseError: If YAML parsing fails
        """
        pass

    @abstractmethod
    def exists(self, path: str) -> bool:
        """Check if configuration exists at the path.

        Args:
            path: Path to check

        Returns:
            True if configuration exists, False otherwise
        """
        pass

    @abstractmethod
    def list_files(self, pattern: str) -> list[str]:
        """List files matching a pattern.

        Args:
            pattern: Glob pattern to match (e.g., "dev/pipelines/*.json")

        Returns:
            List of matching file paths
        """
        pass


class LocalConfigSource(ConfigSource):
    """Load configuration from local filesystem.

    Supports both JSON and YAML files based on extension.

    Attributes:
        base_path: Base directory for configuration files
    """

    def __init__(self, base_path: Path) -> None:
        """Initialize LocalConfigSource.

        Args:
            base_path: Base directory for configuration files
        """
        self.base_path = base_path

    def load(self, path: str) -> dict[str, Any]:
        """Load JSON/YAML file from local filesystem.

        Args:
            path: Relative path to the configuration file

        Returns:
            Configuration dictionary

        Raises:
            SourceNotFoundError: If file doesn't exist
            YAMLParseError: If YAML/JSON parsing fails
        """
        full_path = self.base_path / path

        if not full_path.exists():
            raise SourceNotFoundError(
                message=f"Configuration file not found: {path}",
                field_path=str(full_path),
                expected="File to exist",
                suggestion=f"Create the file at {full_path}",
            )

        try:
            content = full_path.read_text(encoding="utf-8")

            if path.endswith((".yaml", ".yml")):
                result: dict[str, Any] = yaml.safe_load(content) or {}
                return result
            elif path.endswith(".json"):
                json_result: dict[str, Any] = json.loads(content)
                return json_result
            else:
                # Try YAML first, then JSON
                try:
                    fallback: dict[str, Any] = yaml.safe_load(content) or {}
                    return fallback
                except yaml.YAMLError:
                    json_fallback: dict[str, Any] = json.loads(content)
                    return json_fallback

        except yaml.YAMLError as e:
            line_number = None
            if hasattr(e, "problem_mark") and e.problem_mark:
                line_number = e.problem_mark.line + 1

            raise YAMLParseError(
                message=f"Invalid YAML syntax in {path}",
                field_path=str(full_path),
                expected="Valid YAML syntax",
                suggestion="Check for missing colons, incorrect indentation, or unquoted special characters",
                line_number=line_number,
            ) from e

        except json.JSONDecodeError as e:
            raise YAMLParseError(
                message=f"Invalid JSON syntax in {path}: {e.msg}",
                field_path=str(full_path),
                expected="Valid JSON syntax",
                suggestion="Check for missing commas, brackets, or quotes",
                line_number=e.lineno,
            ) from e

    def exists(self, path: str) -> bool:
        """Check if file exists locally.

        Args:
            path: Relative path to check

        Returns:
            True if file exists, False otherwise
        """
        return (self.base_path / path).exists()

    def list_files(self, pattern: str) -> list[str]:
        """List files matching a glob pattern.

        Args:
            pattern: Glob pattern relative to base_path

        Returns:
            List of matching file paths (relative to base_path)
        """
        full_pattern = str(self.base_path / pattern)
        matches = glob.glob(full_pattern)
        # Return paths relative to base_path
        return [str(Path(m).relative_to(self.base_path)) for m in matches]


class S3ConfigSource(ConfigSource):
    """Load configuration from S3 bucket.

    Lazily initializes the S3 client on first use.

    Fails closed: only a real "not found" (404 / NoSuchKey) means the object is
    missing. Any other error (AccessDenied, expired credentials, a bucket owned
    by another account) raises :class:`ConfigurationError`, so a deploy never
    silently goes ahead without the configuration it was told to read.

    Attributes:
        bucket_name: S3 bucket name
        expected_bucket_owner: Optional 12-digit account id passed as
            ``ExpectedBucketOwner`` on every call; S3 refuses the call when the
            bucket belongs to another account.
    """

    #: Error codes S3 returns for a missing object or key prefix.
    _NOT_FOUND_CODES = frozenset({"404", "NoSuchKey", "NotFound"})

    def __init__(self, bucket_name: str, expected_bucket_owner: str | None = None) -> None:
        """Initialize S3ConfigSource.

        Args:
            bucket_name: S3 bucket name
            expected_bucket_owner: Optional account id the bucket must belong to
        """
        self.bucket_name = bucket_name
        self.expected_bucket_owner = expected_bucket_owner
        self._s3_client: Any = None

    def _owner_args(self) -> dict[str, str]:
        """``ExpectedBucketOwner`` kwargs for an S3 call, when an owner is set."""
        if self.expected_bucket_owner:
            return {"ExpectedBucketOwner": self.expected_bucket_owner}
        return {}

    @classmethod
    def _is_not_found(cls, error: Exception) -> bool:
        """True when ``error`` is S3 saying the object does not exist."""
        response = getattr(error, "response", None)
        if not isinstance(response, dict):
            return False
        code = str(response.get("Error", {}).get("Code", ""))
        return code in cls._NOT_FOUND_CODES

    def _access_error(self, path: str, error: Exception) -> ConfigurationError:
        """A fail-closed error for any S3 failure that is not "not found"."""
        response = getattr(error, "response", None)
        code = ""
        if isinstance(response, dict):
            code = str(response.get("Error", {}).get("Code", ""))
        return ConfigurationError(
            f"Could not read s3://{self.bucket_name}/{path}: {code or type(error).__name__}",
            field_path=f"s3://{self.bucket_name}/{path}",
            suggestion=(
                "Check the deploy credentials can read this bucket and key, and that "
                "the bucket belongs to the expected account"
            ),
        )

    @property
    def s3_client(self):
        """Lazily initialize S3 client."""
        if self._s3_client is None:
            import boto3

            self._s3_client = boto3.client("s3")
        return self._s3_client

    def load(self, path: str) -> dict[str, Any]:
        """Load JSON file from S3.

        Args:
            path: S3 object key

        Returns:
            Configuration dictionary

        Raises:
            SourceNotFoundError: If object doesn't exist
        """
        try:
            response = self.s3_client.get_object(
                Bucket=self.bucket_name, Key=path, **self._owner_args()
            )
        except Exception as e:
            if self._is_not_found(e):
                raise SourceNotFoundError(
                    message=f"Configuration not found in S3: s3://{self.bucket_name}/{path}",
                    field_path=f"s3://{self.bucket_name}/{path}",
                    expected="S3 object to exist",
                    suggestion=f"Upload configuration to s3://{self.bucket_name}/{path}",
                ) from e
            raise self._access_error(path, e) from e

        content = response["Body"].read().decode("utf-8")
        try:
            parsed: dict[str, Any] = json.loads(content)
        except json.JSONDecodeError as e:
            raise YAMLParseError(
                message=f"Invalid JSON syntax in s3://{self.bucket_name}/{path}: {e.msg}",
                field_path=f"s3://{self.bucket_name}/{path}",
                expected="Valid JSON syntax",
                suggestion="Check for missing commas, brackets, or quotes",
                line_number=e.lineno,
            ) from e
        return parsed

    def exists(self, path: str) -> bool:
        """Check if object exists in S3.

        Args:
            path: S3 object key

        Returns:
            True if object exists, False if S3 says it does not

        Raises:
            ConfigurationError: On any other S3 error (fail closed)
        """
        try:
            self.s3_client.head_object(Bucket=self.bucket_name, Key=path, **self._owner_args())
            return True
        except Exception as e:
            if self._is_not_found(e):
                return False
            raise self._access_error(path, e) from e

    def list_files(self, pattern: str) -> list[str]:
        """List objects matching a prefix pattern.

        Note: S3 doesn't support glob patterns, so this uses prefix matching.
        The pattern is converted to a prefix by taking everything before the first *.

        Args:
            pattern: Pattern like "dev/pipelines/*.json"

        Returns:
            List of matching object keys
        """
        # Convert glob pattern to S3 prefix
        prefix = pattern.split("*")[0] if "*" in pattern else pattern
        suffix = pattern.split("*")[-1] if "*" in pattern else ""

        try:
            paginator = self.s3_client.get_paginator("list_objects_v2")
            pages = paginator.paginate(Bucket=self.bucket_name, Prefix=prefix, **self._owner_args())

            matches = []
            for page in pages:
                for obj in page.get("Contents", []):
                    key = obj["Key"]
                    if suffix and not key.endswith(suffix):
                        continue
                    matches.append(key)

            return matches

        except Exception as e:
            # An empty prefix is an empty page, not an error, so every error here
            # (AccessDenied, NoSuchBucket, expired credentials) fails closed.
            raise self._access_error(prefix, e) from e


class ConfigLoader:
    """Main configuration loader that orchestrates source selection.

    Handles loading deploy-config.yaml and environment-specific configurations
    from either local filesystem or S3 based on the config_bucket setting.

    Attributes:
        project_root: Root directory of the project
    """

    def __init__(self, project_root: Path) -> None:
        """Initialize ConfigLoader.

        Args:
            project_root: Root directory of the project
        """
        self.project_root = project_root
        self._local_source = LocalConfigSource(project_root)

    def load_deploy_config(self) -> DeploymentConfigYAML:
        """Load and validate deploy-config.yaml.

        Reads ``deploy-config.yaml`` at the project root, unless
        ``DeployConfig.PATH_ENV`` names an absolute path to another file. That lets a
        test or an operator synthesize for another Region without overwriting the
        git-ignored default.

        Returns:
            Validated DeploymentConfigYAML instance

        Raises:
            SourceNotFoundError: If the deploy config file doesn't exist
            YAMLParseError: If YAML parsing fails
            ValidationError: If validation fails
        """
        from config.models.yaml_models import DeploymentConfigYAML
        from constants import DeployConfig

        override = os.environ.get(DeployConfig.PATH_ENV)
        if override:
            override_path = Path(override)
            if not override_path.is_absolute() or not override_path.is_file():
                raise SourceNotFoundError(
                    message=f"{DeployConfig.PATH_ENV} does not name an existing file: {override}",
                    field_path=DeployConfig.PATH_ENV,
                    expected="An absolute path to an existing deploy config YAML file",
                    suggestion=f"Point {DeployConfig.PATH_ENV} at the file, or unset it",
                )
            data = LocalConfigSource(override_path.parent).load(override_path.name)
        else:
            data = self._local_source.load("deploy-config.yaml")
        return DeploymentConfigYAML.model_validate(data)

    def _get_source(self, config_bucket: str | None) -> ConfigSource:
        """Get the appropriate config source based on config_bucket.

        Args:
            config_bucket: S3 bucket name or None for local mode

        Returns:
            ConfigSource instance
        """
        if config_bucket:
            return S3ConfigSource(config_bucket)
        return self._local_source

    def load_environment_config(
        self,
        environment: str,
        config_bucket: str | None,
    ) -> dict[str, Any]:
        """Load environment-specific configuration.

        Tries to load from both S3 and local sources, merging if both exist.
        Priority: S3 (lower) < Local (higher)

        Args:
            environment: Environment name (e.g., "dev", "prod")
            config_bucket: S3 bucket name or None for local mode

        Returns:
            Environment configuration dictionary (empty if not found)
        """
        from config.merger import ConfigMerger

        merged_config: dict[str, Any] = {}

        # First, try to load from S3 if config_bucket is specified
        if config_bucket:
            s3_source = S3ConfigSource(config_bucket)
            s3_path = f"{environment}/base-config/config.json"
            if s3_source.exists(s3_path):
                merged_config = s3_source.load(s3_path)

        # Then, try to load from local config/environments/{environment}/config.json
        local_path = f"config/environments/{environment}/config.json"
        if self._local_source.exists(local_path):
            local_config = self._local_source.load(local_path)
            if merged_config:
                # Merge S3 config with local config (local takes priority)
                merger = ConfigMerger()
                merged_config = merger.deep_merge(merged_config, local_config)
            else:
                merged_config = local_config

        return merged_config

    def load_pipelines(
        self,
        environment: str,
        config_bucket: str | None,
    ) -> dict[str, Any]:
        """Load pipeline configurations from {env}/pipelines/*.json.

        Args:
            environment: Environment name
            config_bucket: S3 bucket name or None for local mode

        Returns:
            Merged pipeline configurations
        """
        source = self._get_source(config_bucket)
        pattern = f"{environment}/pipelines/*.json"
        files = source.list_files(pattern)

        merged: dict[str, Any] = {}
        for file_path in files:
            try:
                config = source.load(file_path)
                merged.update(config)
            except SourceNotFoundError:
                continue

        return merged

    def load_agents(
        self,
        environment: str,
        config_bucket: str | None,
    ) -> dict[str, Any]:
        """Load agent configurations from {env}/agents/*.json.

        Args:
            environment: Environment name
            config_bucket: S3 bucket name or None for local mode

        Returns:
            Merged agent configurations
        """
        source = self._get_source(config_bucket)
        pattern = f"{environment}/agents/*.json"
        files = source.list_files(pattern)

        merged: dict[str, Any] = {}
        for file_path in files:
            try:
                config = source.load(file_path)
                merged.update(config)
            except SourceNotFoundError:
                continue

        return merged

    def load_base_config(self) -> dict[str, Any]:
        """Load base-config.json from project root.

        Returns:
            Base configuration dictionary (empty if not found)
        """
        if self._local_source.exists("base-config.json"):
            return self._local_source.load("base-config.json")
        return {}
