"""Unit and property-based tests for satellite resource naming.

**Resource Naming Format** — property-based test that output always
matches `{resource_prefix}-{environment}-{purpose}-{accountId}-{region}`.

"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from constants import ResourceNames

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Realistic purpose strings (lowercase, dashes)
purpose_st = st.from_regex(r"\A[a-z][a-z0-9\-]{0,30}\Z", fullmatch=True)

# 12-digit account ID
account_id_st = st.from_regex(r"\A\d{12}\Z", fullmatch=True)

# Valid AWS region
region_st = st.from_regex(r"\A[a-z]{2}-[a-z]{1,10}-\d{1,2}\Z", fullmatch=True)

# Environment
environment_st = st.sampled_from(["dev", "staging", "prod"])

# Resource prefix (short lowercase string)
resource_prefix_st = st.from_regex(r"\A[a-z]{1,6}\Z", fullmatch=True)


# ===================================================================
# Unit tests — satellite_resource_name
# ===================================================================


class TestSatelliteResourceNameUnit:
    """Unit tests for ResourceNames.satellite_resource_name()."""

    def test_basic_format(self):
        result = ResourceNames.satellite_resource_name(
            purpose="connector-artifacts",
            account_id="123456789012",
            region="eu-west-1",
            environment="dev",
            resource_prefix="ml",
        )
        assert result == "ml-dev-connector-artifacts-123456789012-eu-west-1"

    def test_pipeline_io_format(self):
        result = ResourceNames.satellite_resource_name(
            purpose="pipeline-io",
            account_id="999999999999",
            region="us-west-2",
            environment="prod",
            resource_prefix="mlake",
        )
        assert result == "mlake-prod-pipeline-io-999999999999-us-west-2"

    def test_satellite_bus_format(self):
        result = ResourceNames.satellite_resource_name(
            purpose="satellite-bus",
            account_id="111111111111",
            region="ap-southeast-1",
            environment="staging",
            resource_prefix="ml",
        )
        assert result == "ml-staging-satellite-bus-111111111111-ap-southeast-1"

    def test_all_components_present(self):
        result = ResourceNames.satellite_resource_name(
            purpose="satellite-fwd-dlq",
            account_id="222222222222",
            region="eu-central-1",
            environment="dev",
            resource_prefix="ml",
        )
        assert "ml" in result
        assert "dev" in result
        assert "satellite-fwd-dlq" in result
        assert "222222222222" in result
        assert "eu-central-1" in result


# ===================================================================
# Resource Naming Format
# ===================================================================


class TestProperty6ResourceNamingFormat:
    """**Resource Naming Format** — for any valid inputs,
    satellite_resource_name output matches
    `{resource_prefix}-{environment}-{purpose}-{accountId}-{region}`.

    """

    @settings(max_examples=200, deadline=None)
    @given(
        purpose=purpose_st,
        account_id=account_id_st,
        region=region_st,
        environment=environment_st,
        resource_prefix=resource_prefix_st,
    )
    def test_output_matches_expected_pattern(
        self,
        purpose: str,
        account_id: str,
        region: str,
        environment: str,
        resource_prefix: str,
    ):
        """Output always equals {resource_prefix}-{environment}-{purpose}-{accountId}-{region}."""
        result = ResourceNames.satellite_resource_name(
            purpose=purpose,
            account_id=account_id,
            region=region,
            environment=environment,
            resource_prefix=resource_prefix,
        )
        expected = f"{resource_prefix}-{environment}-{purpose}-{account_id}-{region}"
        assert result == expected

    @settings(max_examples=200, deadline=None)
    @given(
        purpose=purpose_st,
        account_id=account_id_st,
        region=region_st,
        environment=environment_st,
        resource_prefix=resource_prefix_st,
    )
    def test_output_contains_all_components(
        self,
        purpose: str,
        account_id: str,
        region: str,
        environment: str,
        resource_prefix: str,
    ):
        """Output contains every input component as a substring."""
        result = ResourceNames.satellite_resource_name(
            purpose=purpose,
            account_id=account_id,
            region=region,
            environment=environment,
            resource_prefix=resource_prefix,
        )
        assert resource_prefix in result
        assert environment in result
        assert purpose in result
        assert account_id in result
        assert region in result

    @settings(max_examples=200, deadline=None)
    @given(
        purpose=purpose_st,
        account_id=account_id_st,
        region=region_st,
        environment=environment_st,
        resource_prefix=resource_prefix_st,
    )
    def test_output_has_exactly_four_dashes_separating_components(
        self,
        purpose: str,
        account_id: str,
        region: str,
        environment: str,
        resource_prefix: str,
    ):
        """The output starts with '{prefix}-{env}-' and ends with '-{account}-{region}'."""
        result = ResourceNames.satellite_resource_name(
            purpose=purpose,
            account_id=account_id,
            region=region,
            environment=environment,
            resource_prefix=resource_prefix,
        )
        assert result.startswith(f"{resource_prefix}-{environment}-")
        assert result.endswith(f"-{account_id}-{region}")
