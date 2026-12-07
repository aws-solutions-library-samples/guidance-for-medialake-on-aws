"""Property-based tests for LayerBuildConfig.

Tests the correctness properties of the LayerBuildConfig dataclass,
including ZIP structure path generation and validation.

**Layer ZIP Structure Correctness**
"""

import re

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from constants import LambdaLayers
from constructs.compute.layer_build_config import LayerBuildConfig

# Test fixture constants (deterministic test inputs, not production defaults)
TEST_RESOURCE_PREFIX = "medialake"

# =============================================================================
# Strategies for generating test data
# =============================================================================

# Valid layer names (alphanumeric with hyphens)
layer_name_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-"),
    min_size=1,
    max_size=50,
).filter(lambda x: x.strip() and not x.startswith("-") and not x.endswith("-"))

# Valid Python versions
python_version_strategy = st.sampled_from(LambdaLayers.PYTHON_VERSIONS)

# Valid architectures
architecture_strategy = st.sampled_from(LambdaLayers.ARCHITECTURES)

# Valid environments
environment_strategy = st.sampled_from(["dev", "staging", "prod"])


# =============================================================================
# Layer ZIP Structure Correctness
# =============================================================================


class TestLayerZIPStructureCorrectness:
    """Layer ZIP Structure Correctness.

    For any layer build with Python version V and architecture A,
    the site_packages_path SHALL match the pattern
    `python/lib/pythonV/site-packages/`.

    """

    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        python_version=python_version_strategy,
        architecture=architecture_strategy,
        environment=environment_strategy,
    )
    def test_site_packages_path_matches_python_version(
        self,
        layer_name: str,
        python_version: str,
        architecture: str,
        environment: str,
    ):
        """site_packages_path contains the correct Python version."""
        config = LayerBuildConfig(
            layer_name=layer_name,
            python_version=python_version,  # type: ignore[arg-type]
            architecture=architecture,  # type: ignore[arg-type]
            environment=environment,
            resource_prefix=TEST_RESOURCE_PREFIX,
        )

        # The path must contain the exact Python version
        assert python_version in config.site_packages_path
        # The path must follow Lambda layer structure
        assert config.site_packages_path == f"python/lib/python{python_version}/site-packages"

    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        python_version=python_version_strategy,
        architecture=architecture_strategy,
        environment=environment_strategy,
    )
    def test_site_packages_path_structure(
        self,
        layer_name: str,
        python_version: str,
        architecture: str,
        environment: str,
    ):
        """site_packages_path follows Lambda layer directory structure."""
        config = LayerBuildConfig(
            layer_name=layer_name,
            python_version=python_version,  # type: ignore[arg-type]
            architecture=architecture,  # type: ignore[arg-type]
            environment=environment,
            resource_prefix=TEST_RESOURCE_PREFIX,
        )

        # Must start with python/lib/
        assert config.site_packages_path.startswith("python/lib/")
        # Must end with /site-packages
        assert config.site_packages_path.endswith("/site-packages")
        # Must contain python version directory
        pattern = r"python/lib/python\d+\.\d+/site-packages"
        assert re.match(pattern, config.site_packages_path)

    def test_python_313_uses_correct_path(self):
        """Python 3.13 uses python3.13 in site_packages_path."""
        config = LayerBuildConfig(
            layer_name="test-layer",
            python_version="3.13",
            architecture="arm64",
            environment="prod",
            resource_prefix=TEST_RESOURCE_PREFIX,
        )
        assert config.site_packages_path == "python/lib/python3.13/site-packages"


# =============================================================================
# Property: Project Name Uniqueness
# =============================================================================


class TestProjectNameUniqueness:
    """Test that project names are unique for different configurations."""

    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        python_version=python_version_strategy,
        architecture=architecture_strategy,
        environment=environment_strategy,
    )
    def test_project_name_contains_all_identifiers(
        self,
        layer_name: str,
        python_version: str,
        architecture: str,
        environment: str,
    ):
        """Project name contains layer name, Python version, architecture, and environment."""
        config = LayerBuildConfig(
            layer_name=layer_name,
            python_version=python_version,  # type: ignore[arg-type]
            architecture=architecture,  # type: ignore[arg-type]
            environment=environment,
            resource_prefix=TEST_RESOURCE_PREFIX,
        )

        project_name = config.project_name
        py_version_no_dot = python_version.replace(".", "")

        assert layer_name in project_name
        assert py_version_no_dot in project_name
        assert architecture in project_name
        assert environment in project_name
        assert project_name.startswith(TEST_RESOURCE_PREFIX)

    def test_different_architectures_different_names(self):
        """Different architectures produce different project names."""
        config_x86 = LayerBuildConfig(
            layer_name="test",
            python_version="3.13",
            architecture="x86_64",
            environment="dev",
            resource_prefix=TEST_RESOURCE_PREFIX,
        )
        config_arm = LayerBuildConfig(
            layer_name="test",
            python_version="3.13",
            architecture="arm64",
            environment="dev",
            resource_prefix=TEST_RESOURCE_PREFIX,
        )
        assert config_x86.project_name != config_arm.project_name


# =============================================================================
# Property: SSM Path Consistency
# =============================================================================


class TestSSMPathConsistency:
    """Test SSM path generation consistency."""

    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        python_version=python_version_strategy,
        architecture=architecture_strategy,
        environment=environment_strategy,
    )
    def test_ssm_path_prefix_format(
        self,
        layer_name: str,
        python_version: str,
        architecture: str,
        environment: str,
    ):
        """SSM path prefix follows expected format."""
        config = LayerBuildConfig(
            layer_name=layer_name,
            python_version=python_version,  # type: ignore[arg-type]
            architecture=architecture,  # type: ignore[arg-type]
            environment=environment,
            resource_prefix=TEST_RESOURCE_PREFIX,
        )

        ssm_prefix = config.ssm_path_prefix
        expected = f"/{TEST_RESOURCE_PREFIX}/{environment}/layers/{layer_name}/python{python_version}/{architecture}"
        assert ssm_prefix == expected

    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        python_version=python_version_strategy,
        architecture=architecture_strategy,
        environment=environment_strategy,
    )
    def test_ssm_arn_path_extends_prefix(
        self,
        layer_name: str,
        python_version: str,
        architecture: str,
        environment: str,
    ):
        """SSM ARN path extends the prefix with /arn."""
        config = LayerBuildConfig(
            layer_name=layer_name,
            python_version=python_version,  # type: ignore[arg-type]
            architecture=architecture,  # type: ignore[arg-type]
            environment=environment,
            resource_prefix=TEST_RESOURCE_PREFIX,
        )

        assert config.ssm_arn_path == f"{config.ssm_path_prefix}/arn"
        assert config.ssm_version_path == f"{config.ssm_path_prefix}/version"
        assert config.ssm_built_at_path == f"{config.ssm_path_prefix}/built-at"


# =============================================================================
# Property: Lambda Runtime Correctness
# =============================================================================


class TestLambdaRuntimeCorrectness:
    """Test Lambda runtime string generation."""

    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        python_version=python_version_strategy,
        architecture=architecture_strategy,
        environment=environment_strategy,
    )
    def test_lambda_runtime_format(
        self,
        layer_name: str,
        python_version: str,
        architecture: str,
        environment: str,
    ):
        """Lambda runtime follows python{version} format."""
        config = LayerBuildConfig(
            layer_name=layer_name,
            python_version=python_version,  # type: ignore[arg-type]
            architecture=architecture,  # type: ignore[arg-type]
            environment=environment,
            resource_prefix=TEST_RESOURCE_PREFIX,
        )

        assert config.lambda_runtime == f"python{python_version}"
        assert config.lambda_runtime in LambdaLayers.COMPATIBLE_RUNTIMES


# =============================================================================
# Property: CodeBuild Image Selection
# =============================================================================


class TestCodeBuildImageSelection:
    """Test CodeBuild image selection."""

    @settings(max_examples=100)
    @given(
        layer_name=layer_name_strategy,
        python_version=python_version_strategy,
        architecture=architecture_strategy,
        environment=environment_strategy,
    )
    def test_codebuild_image_matches_config(
        self,
        layer_name: str,
        python_version: str,
        architecture: str,
        environment: str,
    ):
        """CodeBuild image matches Python version and architecture."""
        config = LayerBuildConfig(
            layer_name=layer_name,
            python_version=python_version,  # type: ignore[arg-type]
            architecture=architecture,  # type: ignore[arg-type]
            environment=environment,
            resource_prefix=TEST_RESOURCE_PREFIX,
        )

        image = config.codebuild_image

        # Image should contain Python version
        assert f"python{python_version}" in image

        # Image should match architecture
        if architecture == "arm64":
            assert "aarch64" in image
        else:
            assert "x86_64" in image


# =============================================================================
# Property: Build Matrix Completeness
# =============================================================================


class TestBuildMatrixCompleteness:
    """Test build matrix generation."""

    @settings(max_examples=50)
    @given(
        layer_name=layer_name_strategy,
        environment=environment_strategy,
    )
    def test_generate_all_variants_produces_two(
        self,
        layer_name: str,
        environment: str,
    ):
        """generate_all_variants produces exactly 2 variants (py313 × 2 arches)."""
        variants = LayerBuildConfig.generate_all_variants(
            layer_name,
            environment,
            resource_prefix=TEST_RESOURCE_PREFIX,
        )
        assert len(variants) == 2

    @settings(max_examples=50)
    @given(
        layer_name=layer_name_strategy,
        environment=environment_strategy,
    )
    def test_generate_all_variants_covers_all_combinations(
        self,
        layer_name: str,
        environment: str,
    ):
        """generate_all_variants covers all Python × architecture combinations."""
        variants = LayerBuildConfig.generate_all_variants(
            layer_name,
            environment,
            resource_prefix=TEST_RESOURCE_PREFIX,
        )

        # Extract unique combinations
        combinations = {(v.python_version, v.architecture) for v in variants}

        # Should have both py313 combinations (3.12 removed)
        expected = {
            ("3.13", "x86_64"),
            ("3.13", "arm64"),
        }
        assert combinations == expected

    @settings(max_examples=50)
    @given(
        layer_name=layer_name_strategy,
        environment=environment_strategy,
    )
    def test_generate_all_variants_same_layer_and_env(
        self,
        layer_name: str,
        environment: str,
    ):
        """All variants have the same layer_name and environment."""
        variants = LayerBuildConfig.generate_all_variants(
            layer_name,
            environment,
            resource_prefix=TEST_RESOURCE_PREFIX,
        )

        for variant in variants:
            assert variant.layer_name == layer_name
            assert variant.environment == environment


# =============================================================================
# Validation Tests
# =============================================================================


class TestValidation:
    """Test input validation."""

    def test_invalid_python_version_raises(self):
        """Invalid Python version raises ValueError."""
        with pytest.raises(ValueError, match="Invalid python_version"):
            LayerBuildConfig(
                layer_name="test",
                python_version="3.11",  # type: ignore[arg-type]
                architecture="x86_64",
                environment="dev",
                resource_prefix=TEST_RESOURCE_PREFIX,
            )

    def test_invalid_architecture_raises(self):
        """Invalid architecture raises ValueError."""
        with pytest.raises(ValueError, match="Invalid architecture"):
            LayerBuildConfig(
                layer_name="test",
                python_version="3.13",
                architecture="amd64",  # type: ignore[arg-type]
                environment="dev",
                resource_prefix=TEST_RESOURCE_PREFIX,
            )

    def test_empty_layer_name_raises(self):
        """Empty layer name raises ValueError."""
        with pytest.raises(ValueError, match="layer_name cannot be empty"):
            LayerBuildConfig(
                layer_name="",
                python_version="3.13",
                architecture="x86_64",
                environment="dev",
                resource_prefix=TEST_RESOURCE_PREFIX,
            )

    def test_whitespace_layer_name_raises(self):
        """Whitespace-only layer name raises ValueError."""
        with pytest.raises(ValueError, match="layer_name cannot be empty"):
            LayerBuildConfig(
                layer_name="   ",
                python_version="3.13",
                architecture="x86_64",
                environment="dev",
                resource_prefix=TEST_RESOURCE_PREFIX,
            )

    def test_empty_environment_raises(self):
        """Empty environment raises ValueError."""
        with pytest.raises(ValueError, match="environment cannot be empty"):
            LayerBuildConfig(
                layer_name="test",
                python_version="3.13",
                architecture="x86_64",
                environment="",
                resource_prefix=TEST_RESOURCE_PREFIX,
            )


# =============================================================================
# Immutability Tests
# =============================================================================


class TestImmutability:
    """Test that LayerBuildConfig is immutable."""

    def test_config_is_frozen(self):
        """LayerBuildConfig instances are immutable."""
        config = LayerBuildConfig(
            layer_name="test",
            python_version="3.13",
            architecture="x86_64",
            environment="dev",
            resource_prefix=TEST_RESOURCE_PREFIX,
        )

        with pytest.raises(AttributeError):
            config.layer_name = "modified"  # type: ignore[misc]

    def test_config_is_hashable(self):
        """LayerBuildConfig instances are hashable."""
        config = LayerBuildConfig(
            layer_name="test",
            python_version="3.13",
            architecture="x86_64",
            environment="dev",
            resource_prefix=TEST_RESOURCE_PREFIX,
        )

        # Should be able to use as dict key or in set
        config_set = {config}
        assert config in config_set
