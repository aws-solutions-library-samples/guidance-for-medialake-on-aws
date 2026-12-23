"""Property-based tests for YAML configuration models.

Tests the correctness properties of the YAML configuration models,
including environment name validation, region validation, S3 bucket
name validation, and email validation.

"""

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from config.models.yaml_models import (
    VALID_AWS_REGIONS,
    CognitoInitialUser,
    DeploymentConfigYAML,
    EnvironmentConfig,
)

# =============================================================================
# Strategies for generating test data
# =============================================================================

# Valid environment names: 1-4 lowercase letters only (a-z)
valid_env_name_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz"),
    min_size=1,
    max_size=4,
)

# Invalid environment names: too long (>4 chars)
too_long_env_name_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz"),
    min_size=5,
    max_size=50,
)

# Invalid environment names: contains uppercase
uppercase_env_name_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"),
    min_size=1,
    max_size=4,
).filter(lambda x: x != x.lower() and x.strip())

# Invalid environment names: contains non-letter characters (digits, symbols, hyphens)
invalid_char_env_name_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-_!@#$%^&*()"),
    min_size=1,
    max_size=4,
).filter(lambda x: any(c not in "abcdefghijklmnopqrstuvwxyz" for c in x))

# Valid AWS regions
valid_region_strategy = st.sampled_from(VALID_AWS_REGIONS)

# Invalid AWS regions
invalid_region_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-"),
    min_size=5,
    max_size=20,
).filter(lambda x: x not in VALID_AWS_REGIONS and x.strip())

# Valid S3 bucket names: 3-63 chars, lowercase alphanumeric + hyphens
valid_bucket_name_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-"),
    min_size=3,
    max_size=63,
).filter(lambda x: x and not x.startswith("-") and not x.endswith("-"))

# S3 bucket names with uppercase (should be normalized)
uppercase_bucket_name_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-"),
    min_size=3,
    max_size=63,
).filter(
    lambda x: (
        x
        and not x.startswith("-")
        and not x.endswith("-")
        and x != x.lower()
        and all(c.isalnum() or c == "-" for c in x)
    )
)

# Invalid S3 bucket names: too short
too_short_bucket_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789"),
    min_size=1,
    max_size=2,
)

# Invalid S3 bucket names: too long
too_long_bucket_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789"),
    min_size=64,
    max_size=100,
)

# Valid email addresses
valid_email_strategy = st.builds(
    lambda local, domain, tld: f"{local}@{domain}.{tld}",
    local=st.text(
        alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789._+-"),
        min_size=1,
        max_size=20,
    ).filter(lambda x: x and not x.startswith(".") and not x.endswith(".")),
    domain=st.text(
        alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-"),
        min_size=1,
        max_size=20,
    ).filter(lambda x: x and not x.startswith("-") and not x.endswith("-")),
    tld=st.text(
        alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz"),
        min_size=2,
        max_size=6,
    ),
)

# Invalid emails: missing @
email_missing_at_strategy = st.text(
    alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789."),
    min_size=5,
    max_size=30,
).filter(lambda x: "@" not in x and "." in x)

# Invalid emails: missing domain dot
email_missing_dot_strategy = st.builds(
    lambda local, domain: f"{local}@{domain}",
    local=st.text(
        alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789"),
        min_size=1,
        max_size=10,
    ),
    domain=st.text(
        alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789"),
        min_size=1,
        max_size=10,
    ).filter(lambda x: "." not in x),
)


def create_valid_cognito_config() -> dict:
    """Create a valid Cognito configuration dictionary."""
    return {
        "initial_user": {
            "first_name": "Test",
            "last_name": "User",
            "email": "test@example.com",
        }
    }


def create_valid_environment_config(region: str = "us-west-2") -> dict:
    """Create a valid environment configuration dictionary."""
    return {
        "aws_region": region,
        "cognito": create_valid_cognito_config(),
    }


# =============================================================================
# Environment Name Validation
# =============================================================================


class TestEnvironmentNameValidation:
    """Environment Name Validation.

    For any string that is 1-4 lowercase letters (a-z), the Config_Manager
    SHALL accept it as a valid environment name. For any string exceeding
    4 characters, containing uppercase letters, digits, hyphens, or other
    invalid characters, the Config_Manager SHALL reject it.

    **Environment Name Validation**
    """

    @settings(max_examples=100)
    @given(env_name=valid_env_name_strategy)
    def test_valid_environment_names_accepted(self, env_name: str):
        """Valid environment names (1-4 lowercase letters) are accepted."""
        config_data = {
            "environments": {
                env_name: create_valid_environment_config(),
            }
        }
        config = DeploymentConfigYAML.model_validate(config_data)
        assert env_name in config.environments

    @settings(max_examples=100)
    @given(env_name=too_long_env_name_strategy)
    def test_too_long_environment_names_rejected(self, env_name: str):
        """Environment names exceeding 4 characters are rejected."""
        config_data = {
            "environments": {
                env_name: create_valid_environment_config(),
            }
        }
        with pytest.raises(ValidationError) as exc_info:
            DeploymentConfigYAML.model_validate(config_data)
        assert "exceeds 4 characters" in str(exc_info.value)

    @settings(max_examples=100)
    @given(env_name=uppercase_env_name_strategy)
    def test_uppercase_environment_names_rejected(self, env_name: str):
        """Environment names containing uppercase letters are rejected."""
        assume(len(env_name) <= 4)  # Focus on uppercase issue
        assume(all(c.isalpha() for c in env_name))
        config_data = {
            "environments": {
                env_name: create_valid_environment_config(),
            }
        }
        with pytest.raises(ValidationError) as exc_info:
            DeploymentConfigYAML.model_validate(config_data)
        error_msg = str(exc_info.value).lower()
        assert "must be lowercase" in error_msg or "must contain only letters" in error_msg

    @settings(max_examples=100)
    @given(env_name=invalid_char_env_name_strategy)
    def test_invalid_character_environment_names_rejected(self, env_name: str):
        """Environment names with non-letter characters are rejected."""
        assume(len(env_name) <= 4)
        assume(env_name == env_name.lower())  # Focus on invalid chars
        config_data = {
            "environments": {
                env_name: create_valid_environment_config(),
            }
        }
        with pytest.raises(ValidationError) as exc_info:
            DeploymentConfigYAML.model_validate(config_data)
        assert "must contain only letters" in str(exc_info.value)

    def test_environment_name_cannot_contain_hyphens(self):
        """Environment names cannot contain hyphens (letters only)."""
        config_data = {
            "environments": {
                "de-v": create_valid_environment_config(),
            }
        }
        with pytest.raises(ValidationError) as exc_info:
            DeploymentConfigYAML.model_validate(config_data)
        assert "must contain only letters" in str(exc_info.value)

    def test_environment_name_cannot_contain_digits(self):
        """Environment names cannot contain digits (letters only)."""
        config_data = {
            "environments": {
                "dev1": create_valid_environment_config(),
            }
        }
        with pytest.raises(ValidationError) as exc_info:
            DeploymentConfigYAML.model_validate(config_data)
        assert "must contain only letters" in str(exc_info.value)

    def test_at_least_one_environment_required(self):
        """At least one environment must be defined."""
        config_data = {"environments": {}}
        with pytest.raises(ValidationError) as exc_info:
            DeploymentConfigYAML.model_validate(config_data)
        assert "At least one environment" in str(exc_info.value)


# =============================================================================
# Region Validation Completeness
# =============================================================================


class TestRegionValidation:
    """Region Validation Completeness.

    For any string that is a valid AWS region identifier from the supported
    list, the Config_Manager SHALL accept it. For any string that is not in
    the supported regions list, the Config_Manager SHALL reject it with an
    error listing valid regions.

    **Region Validation Completeness**
    """

    @settings(max_examples=100)
    @given(region=valid_region_strategy)
    def test_valid_regions_accepted(self, region: str):
        """Valid AWS regions from the supported list are accepted."""
        config = EnvironmentConfig.model_validate(
            {
                "aws_region": region,
                "cognito": create_valid_cognito_config(),
            }
        )
        assert config.aws_region == region

    @settings(max_examples=100)
    @given(region=invalid_region_strategy)
    def test_invalid_regions_rejected(self, region: str):
        """Invalid AWS regions are rejected with error listing valid regions."""
        with pytest.raises(ValidationError) as exc_info:
            EnvironmentConfig.model_validate(
                {
                    "aws_region": region,
                    "cognito": create_valid_cognito_config(),
                }
            )
        error_str = str(exc_info.value)
        assert "not supported" in error_str or "Valid regions" in error_str

    def test_all_valid_regions_accepted(self):
        """All regions in VALID_AWS_REGIONS are accepted."""
        for region in VALID_AWS_REGIONS:
            config = EnvironmentConfig.model_validate(
                {
                    "aws_region": region,
                    "cognito": create_valid_cognito_config(),
                }
            )
            assert config.aws_region == region

    def test_invalid_region_error_lists_valid_options(self):
        """Invalid region error message lists valid regions."""
        with pytest.raises(ValidationError) as exc_info:
            EnvironmentConfig.model_validate(
                {
                    "aws_region": "invalid-region-xyz",
                    "cognito": create_valid_cognito_config(),
                }
            )
        error_str = str(exc_info.value)
        # Should list at least some valid regions
        assert "us-east-1" in error_str or "Valid regions" in error_str


# =============================================================================
# S3 Bucket Name Validation and Normalization
# =============================================================================


class TestS3BucketNameValidation:
    """S3 Bucket Name Validation and Normalization.

    For any string that is 3-63 characters containing only lowercase
    alphanumeric characters and hyphens, the Config_Manager SHALL accept it.
    For any valid bucket name containing uppercase letters, the Config_Manager
    SHALL normalize to lowercase. For any string outside length bounds or
    containing invalid characters, the Config_Manager SHALL reject it.

    **S3 Bucket Name Validation and Normalization**
    """

    @settings(max_examples=100)
    @given(bucket_name=valid_bucket_name_strategy)
    def test_valid_bucket_names_accepted(self, bucket_name: str):
        """Valid S3 bucket names (3-63 chars, lowercase alphanumeric + hyphens) are accepted."""
        config = DeploymentConfigYAML.model_validate(
            {
                "config_bucket": bucket_name,
                "environments": {
                    "dev": create_valid_environment_config(),
                },
            }
        )
        assert config.config_bucket == bucket_name.lower()

    @settings(max_examples=100)
    @given(bucket_name=uppercase_bucket_name_strategy)
    def test_uppercase_bucket_names_normalized(self, bucket_name: str):
        """Bucket names with uppercase letters are normalized to lowercase."""
        config = DeploymentConfigYAML.model_validate(
            {
                "config_bucket": bucket_name,
                "environments": {
                    "dev": create_valid_environment_config(),
                },
            }
        )
        assert config.config_bucket == bucket_name.lower()
        assert config.config_bucket == config.config_bucket.lower()

    @settings(max_examples=100)
    @given(bucket_name=too_short_bucket_strategy)
    def test_too_short_bucket_names_rejected(self, bucket_name: str):
        """Bucket names shorter than 3 characters are rejected."""
        with pytest.raises(ValidationError) as exc_info:
            DeploymentConfigYAML.model_validate(
                {
                    "config_bucket": bucket_name,
                    "environments": {
                        "dev": create_valid_environment_config(),
                    },
                }
            )
        assert "3-63 characters" in str(exc_info.value)

    @settings(max_examples=100)
    @given(bucket_name=too_long_bucket_strategy)
    def test_too_long_bucket_names_rejected(self, bucket_name: str):
        """Bucket names longer than 63 characters are rejected."""
        with pytest.raises(ValidationError) as exc_info:
            DeploymentConfigYAML.model_validate(
                {
                    "config_bucket": bucket_name,
                    "environments": {
                        "dev": create_valid_environment_config(),
                    },
                }
            )
        assert "3-63 characters" in str(exc_info.value)

    def test_bucket_name_with_invalid_chars_rejected(self):
        """Bucket names with invalid characters are rejected."""
        with pytest.raises(ValidationError) as exc_info:
            DeploymentConfigYAML.model_validate(
                {
                    "config_bucket": "my_bucket_name",  # underscore is invalid
                    "environments": {
                        "dev": create_valid_environment_config(),
                    },
                }
            )
        assert (
            "alphanumeric" in str(exc_info.value).lower() or "hyphen" in str(exc_info.value).lower()
        )

    def test_bucket_name_cannot_start_with_hyphen(self):
        """Bucket names cannot start with a hyphen."""
        with pytest.raises(ValidationError) as exc_info:
            DeploymentConfigYAML.model_validate(
                {
                    "config_bucket": "-mybucket",
                    "environments": {
                        "dev": create_valid_environment_config(),
                    },
                }
            )
        assert "hyphen" in str(exc_info.value).lower()

    def test_bucket_name_cannot_end_with_hyphen(self):
        """Bucket names cannot end with a hyphen."""
        with pytest.raises(ValidationError) as exc_info:
            DeploymentConfigYAML.model_validate(
                {
                    "config_bucket": "mybucket-",
                    "environments": {
                        "dev": create_valid_environment_config(),
                    },
                }
            )
        assert "hyphen" in str(exc_info.value).lower()

    def test_none_bucket_uses_local_mode(self):
        """None/omitted config_bucket uses local filesystem mode."""
        config = DeploymentConfigYAML.model_validate(
            {
                "environments": {
                    "dev": create_valid_environment_config(),
                }
            }
        )
        assert config.config_bucket is None


# =============================================================================
# Email Validation
# =============================================================================


class TestEmailValidation:
    """Email Validation.

    For any string containing exactly one `@` symbol followed by a domain
    with at least one `.`, the Config_Manager SHALL accept it as a valid
    email. For any string not matching this pattern (missing @, missing
    domain, missing TLD), the Config_Manager SHALL reject it.

    **Email Validation**
    """

    @settings(max_examples=100)
    @given(email=valid_email_strategy)
    def test_valid_emails_accepted(self, email: str):
        """Valid emails (local@domain.tld) are accepted."""
        user = CognitoInitialUser.model_validate(
            {
                "first_name": "Test",
                "last_name": "User",
                "email": email,
            }
        )
        assert user.email == email

    @settings(max_examples=100)
    @given(email=email_missing_at_strategy)
    def test_emails_missing_at_rejected(self, email: str):
        """Emails missing @ symbol are rejected."""
        with pytest.raises(ValidationError) as exc_info:
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": email,
                }
            )
        assert "@" in str(exc_info.value).lower() or "email" in str(exc_info.value).lower()

    @settings(max_examples=100)
    @given(email=email_missing_dot_strategy)
    def test_emails_missing_domain_dot_rejected(self, email: str):
        """Emails with domain missing dot are rejected."""
        with pytest.raises(ValidationError) as exc_info:
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": email,
                }
            )
        assert "." in str(exc_info.value) or "domain" in str(exc_info.value).lower()

    def test_email_with_multiple_at_rejected(self):
        """Emails with multiple @ symbols are rejected."""
        with pytest.raises(ValidationError):
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": "test@@example.com",
                }
            )

    def test_email_with_empty_local_part_rejected(self):
        """Emails with empty local part are rejected."""
        with pytest.raises(ValidationError):
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": "@example.com",
                }
            )

    def test_email_with_empty_domain_rejected(self):
        """Emails with empty domain are rejected."""
        with pytest.raises(ValidationError):
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": "test@",
                }
            )

    def test_email_with_empty_tld_rejected(self):
        """Emails with empty TLD segment are rejected."""
        with pytest.raises(ValidationError):
            CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": "test@example.",
                }
            )

    def test_valid_email_examples(self):
        """Common valid email formats are accepted."""
        valid_emails = [
            "user@example.com",
            "user.name@example.com",
            "user+tag@example.com",
            "user@subdomain.example.com",
            "user@example.co.uk",
            "admin@company.org",
        ]
        for email in valid_emails:
            user = CognitoInitialUser.model_validate(
                {
                    "first_name": "Test",
                    "last_name": "User",
                    "email": email,
                }
            )
            assert user.email == email


# =============================================================================
# Resource Prefix Validation (deploy-config.yaml global + per-env override)
# =============================================================================


class TestResourcePrefixValidation:
    """resource_prefix in deploy-config.yaml (optional, global + per-env).

    Valid values match ``^[a-z][a-z0-9]{1,9}$`` (2-10 lowercase alphanumeric,
    starting with a letter) — the same contract as
    DeploymentSection.resource_prefix in merged_models.py.
    """

    @pytest.mark.parametrize("prefix", ["ml", "ml2", "mlake", "abc123defg"])
    def test_valid_global_prefix_accepted(self, prefix: str):
        """Valid global resource_prefix values are accepted."""
        config = DeploymentConfigYAML(
            resource_prefix=prefix,
            environments={"dev": create_valid_environment_config()},
        )
        assert config.resource_prefix == prefix

    @pytest.mark.parametrize(
        "prefix",
        [
            "m",  # too short (min 2)
            "abc123defg1",  # too long (max 10)
            "ML2",  # uppercase
            "2ml",  # must start with a letter
            "ml-2",  # hyphen not allowed
            "ml_2",  # underscore not allowed
        ],
    )
    def test_invalid_global_prefix_rejected(self, prefix: str):
        """Invalid global resource_prefix values are rejected."""
        with pytest.raises(ValidationError):
            DeploymentConfigYAML(
                resource_prefix=prefix,
                environments={"dev": create_valid_environment_config()},
            )

    def test_per_environment_override_accepted(self):
        """A per-environment resource_prefix override is accepted."""
        env = create_valid_environment_config()
        env["resource_prefix"] = "ml2dev"
        config = DeploymentConfigYAML(
            resource_prefix="ml2",
            environments={"dev": env},
        )
        assert config.environments["dev"].resource_prefix == "ml2dev"

    def test_invalid_per_environment_override_rejected(self):
        """An invalid per-environment resource_prefix is rejected."""
        env = create_valid_environment_config()
        env["resource_prefix"] = "Not-Valid"
        with pytest.raises(ValidationError):
            DeploymentConfigYAML(environments={"dev": env})

    def test_prefix_optional_for_backward_compatibility(self):
        """Configs without resource_prefix stay valid (base-config fallback)."""
        config = DeploymentConfigYAML(environments={"dev": create_valid_environment_config()})
        assert config.resource_prefix is None
        assert config.environments["dev"].resource_prefix is None
