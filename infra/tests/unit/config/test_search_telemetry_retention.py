"""Per-environment retention for the search telemetry stream.

The `query -> impression -> click` stream ships with a retention default
that treats it as a quality-MEASUREMENT window. That default is deliberately wrong for one
important case, which is the whole reason it is configurable: **fine-tuning a ranking model on
implicit relevance judgements wants a long, dense history**, and a deployment doing that should be
able to keep years without editing code or forking the ISM policy.

So the properties worth pinning are the two the feature turns on:

* a long value is accepted and reaches the policy — no cap, no clamp;
* an omitted block still yields a BOUNDED stream, because the failure mode of a missing default
  here is an index that never expires.

Plus the one ordering guard: an index deleted before it rolls over is the live write index.

"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from config.models.merged_models import SearchTelemetrySection
from config.models.yaml_models import EnvironmentConfig, SearchTelemetryConfig
from constants import OpenSearch as OsConst


def _delete_age(policy: dict) -> int:
    for state in policy["policy"]["states"]:
        for transition in state.get("transitions", []):
            if transition.get("state_name") == "delete":
                return int(transition["conditions"]["min_index_age"].removesuffix("d"))
    raise AssertionError("no delete transition in the policy")


def _rollover_age(policy: dict) -> int:
    hot = next(s for s in policy["policy"]["states"] if s["name"] == "hot")
    return int(hot["actions"][0]["rollover"]["min_index_age"].removesuffix("d"))


class TestTheDefaultIsBounded:
    """An omitted block must not mean "keep forever".

    A stream with no expiry is a disk-space incident on a delay, and telemetry is the
    highest-write-rate index in the product.
    """

    def test_the_yaml_model_defaults_to_the_shipped_policy(self):
        config = SearchTelemetryConfig()
        assert config.retention_hot_days == OsConst.SEARCH_TELEMETRY_DEFAULT_HOT_DAYS
        assert config.retention_total_days == OsConst.SEARCH_TELEMETRY_DEFAULT_TOTAL_DAYS

    def test_the_merged_section_defaults_to_the_same_values(self):
        """Two models, one default. A drift between them would make the merged view disagree with
        what the YAML validated."""
        assert SearchTelemetrySection().model_dump() == SearchTelemetryConfig().model_dump()

    def test_an_environment_that_omits_the_block_still_gets_the_default(self):
        env = EnvironmentConfig(
            aws_region="us-east-1",
            cognito={
                "initial_user": {
                    "first_name": "A",
                    "last_name": "B",
                    "email": "a@example.com",
                }
            },
        )
        # Asserted against the constant, not a literal: the literal is what drifted when the
        # default moved from 90d to a year, and a config default that disagrees with the policy it
        # configures produces an environment nobody asked for.
        assert (
            env.search_telemetry.retention_total_days == OsConst.SEARCH_TELEMETRY_DEFAULT_TOTAL_DAYS
        )
        assert env.search_telemetry.retention_hot_days == OsConst.SEARCH_TELEMETRY_DEFAULT_HOT_DAYS


class TestALongRetentionIsAccepted:
    """The reason this is configurable at all."""

    @pytest.mark.parametrize("total", [180, 365, 1095, 3650])
    def test_no_upper_bound_is_imposed(self, total):
        # Deliberately uncapped: whoever configures a fine-tuning corpus knows their search
        # volume better than a default can.
        assert SearchTelemetryConfig(retention_total_days=total).retention_total_days == total

    def test_a_configured_value_reaches_the_ism_policy(self):
        config = SearchTelemetryConfig(retention_hot_days=90, retention_total_days=1095)
        policy = OsConst.search_telemetry_ism_policy_body(
            hot_days=config.retention_hot_days, total_days=config.retention_total_days
        )
        assert _rollover_age(policy) == 90
        assert _delete_age(policy) == 1095

    def test_it_may_exceed_the_audit_stream(self):
        """Telemetry outliving activity-events is legitimate, and at the shipped default it does.

        This test predates that: it was written when the default was 90d and this was the case the
        knob existed for. Keeping it still earns its place — it forbids a cap anywhere in the
        chain, and the 730d it uses is past both the default and activity-events' 30d."""
        policy = OsConst.search_telemetry_ism_policy_body(total_days=730)
        assert _delete_age(policy) > _delete_age(OsConst.ACTIVITY_EVENTS_ISM_POLICY_BODY)

    def test_the_description_records_the_configured_retention(self):
        """So an operator reading the policy in OpenSearch can see what it will do without
        deriving it from the state machine."""
        policy = OsConst.search_telemetry_ism_policy_body(total_days=1095)
        assert "1095d" in policy["policy"]["description"]


class TestDeletionMustOutlastRollover:
    """An index deleted before it rolls over is the LIVE WRITE INDEX.

    Sharper than the equivalent check on the cost tiers: there the warm copy is a projection, here
    the hot index is the write target, so an inverted window destroys the index events are actively
    being written to.
    """

    def test_an_inverted_window_is_refused(self):
        with pytest.raises(ValidationError, match="must exceed"):
            SearchTelemetryConfig(retention_hot_days=90, retention_total_days=30)

    def test_equal_values_are_refused_too(self):
        # Equal leaves the read-only state no window to exist in.
        with pytest.raises(ValidationError, match="must exceed"):
            SearchTelemetryConfig(retention_hot_days=30, retention_total_days=30)

    def test_the_message_names_both_values_and_says_why(self):
        with pytest.raises(ValidationError) as exc:
            SearchTelemetryConfig(retention_hot_days=60, retention_total_days=45)
        message = str(exc.value)
        assert "45" in message and "60" in message
        assert "live write index" in message

    @pytest.mark.parametrize(
        ("hot", "total"),
        [(1, 2), (30, 90), (90, 1095)],
    )
    def test_a_valid_window_is_accepted(self, hot, total):
        config = SearchTelemetryConfig(retention_hot_days=hot, retention_total_days=total)
        assert config.retention_hot_days == hot

    @pytest.mark.parametrize("bad", [0, -1])
    def test_a_non_positive_rollover_is_refused(self, bad):
        with pytest.raises(ValidationError):
            SearchTelemetryConfig(retention_hot_days=bad)


class TestTheBlockRejectsTypos:
    def test_an_unknown_key_is_refused_rather_than_ignored(self):
        """`extra="forbid"`, like every other config block here. A silently-ignored
        `retention_days` would read as configured retention and do nothing."""
        with pytest.raises(ValidationError):
            SearchTelemetryConfig(retention_days=365)
