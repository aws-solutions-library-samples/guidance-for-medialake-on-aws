"""The invocations fast tier is explicitly mapped and its lifecycle is configured.

Mirrors the discipline of ``test_cost_mappings.py``: the mapping is strict, the
durations come from the caller, an impossible window is refused, the warm state is
read-only and merged, and the ISM template targets only this stream. Those are the
properties that make deleting an index safe and keep one domain's stray field from
creating a permanent mapping entry in a shared index.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_PATH = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "models"
    / "workers"
    / "invocations_indexer"
    / "invocations_mappings.py"
)


def _load():
    spec = importlib.util.spec_from_file_location("invocations_mappings_under_test", _PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mappings = _load()


def _props() -> dict:
    return mappings.INVOCATIONS_MAPPING["mappings"]["properties"]


class TestTheMappingIsStrict:
    def test_dynamic_is_strict(self) -> None:
        """An unknown field must be a WRITE FAILURE, not a silent dynamic mapping:
        mapping explosions are not recoverable without a reindex."""
        assert mappings.INVOCATIONS_MAPPING["mappings"]["dynamic"] == "strict"

    def test_open_ended_objects_are_flat_not_mapped_per_key(self) -> None:
        """attributes is deliberately open-ended per domain, so mapping its keys
        would let one domain's stray field become a permanent entry in a shared
        index. flat_object keeps them queryable with one mapping entry."""
        assert _props()["attributes"]["type"] == "flat_object"
        assert _props()["caller_context"]["type"] == "flat_object"


class TestFieldsSupportTheQueriesThisTierExistsFor:
    def test_the_scope_is_a_keyword(self) -> None:
        """ "Last X for this thing" is an exact term filter. An analyzed field would
        break it for any id containing punctuation."""
        assert _props()["scope_id"]["type"] == "keyword"

    def test_timestamps_are_real_dates(self) -> None:
        """Unlike the cold tier's varchar: that constraint comes from the Athena
        writer's CAST-from-string, which does not apply here — and range queries and
        date histograms need a real date."""
        assert _props()["started_at"]["type"] == "date"
        assert _props()["completed_at"]["type"] == "date"

    def test_duration_is_numeric_for_sorting(self) -> None:
        assert _props()["duration_ms"]["type"] == "long"

    def test_status_and_error_code_are_keywords(self) -> None:
        assert _props()["status"]["type"] == "keyword"
        assert _props()["error_code"]["type"] == "keyword"

    def test_error_message_is_analysed_for_searching(self) -> None:
        """An operator searches error text; a keyword would only match the whole
        message exactly."""
        assert _props()["error_message"]["type"] == "text"

    def test_usage_quantities_are_mapped_numerics(self) -> None:
        """A dashboard sums and averages these, and an aggregation needs a mapped
        numeric type."""
        usage = _props()["usage"]["properties"]
        assert usage["input_tokens"]["type"] == "long"
        assert usage["output_tokens"]["type"] == "long"
        assert usage["seconds"]["type"] == "double"

    def test_cost_is_scaled_at_the_storage_precision(self) -> None:
        """Matches the decimal(38,12) cold column and the agents cost stream: a
        cheap invocation is around 1e-6 USD and a float accumulates error across
        millions of rows."""
        cost = _props()["cost"]["properties"]
        assert cost["total_cost"]["type"] == "scaled_float"
        assert cost["total_cost"]["scaling_factor"] == 1_000_000_000_000

    def test_cost_status_is_indexed(self) -> None:
        """So a dashboard can EXCLUDE unpriced invocations rather than summing them
        as zero and reporting a discount that did not happen."""
        assert _props()["cost"]["properties"]["status"]["type"] == "keyword"


class TestRolloverWiring:
    def test_the_rollover_alias_is_in_settings(self) -> None:
        """ISM cannot resolve a rollover target without it."""
        settings = mappings.INVOCATIONS_MAPPING["settings"]
        assert (
            settings["index.plugins.index_state_management.rollover_alias"]
            == mappings.INVOCATIONS_WRITE_ALIAS
        )

    def test_the_template_matches_the_stream_pattern(self) -> None:
        body = mappings.invocations_index_template_body()
        assert body["index_patterns"] == [mappings.INVOCATIONS_PATTERN]

    def test_the_template_carries_the_strict_mapping(self) -> None:
        """Applied on ANY creation — rollover, deploy provisioning, or an accidental
        auto-create — so every index in the stream is strict, not just the first."""
        body = mappings.invocations_index_template_body()
        assert body["template"]["mappings"]["dynamic"] == "strict"

    def test_read_and_write_aliases_are_distinct(self) -> None:
        assert mappings.INVOCATIONS_READ_ALIAS != mappings.INVOCATIONS_WRITE_ALIAS


class TestTheLifecycle:
    def test_durations_come_from_the_caller(self) -> None:
        """So dev can run short windows where production keeps months, without a
        code change."""
        body = mappings.invocations_ism_policy_body(hot_days=7, total_days=30)
        states = {s["name"]: s for s in body["policy"]["states"]}
        assert states["hot"]["actions"][0]["rollover"]["min_index_age"] == "7d"
        assert states["warm"]["transitions"][0]["conditions"]["min_index_age"] == "30d"

    def test_a_different_environment_gets_a_different_policy(self) -> None:
        dev = mappings.invocations_ism_policy_body(hot_days=3, total_days=14)
        prod = mappings.invocations_ism_policy_body(hot_days=30, total_days=365)
        assert dev != prod

    @pytest.mark.parametrize(("hot", "total"), [(30, 30), (30, 7)])
    def test_a_window_that_cannot_exist_is_rejected(self, hot: int, total: int) -> None:
        """total <= hot would delete the index before it ever reached warm, which
        reads as "warm is configured" while nothing is ever warm."""
        with pytest.raises(ValueError, match="must exceed"):
            mappings.invocations_ism_policy_body(hot_days=hot, total_days=total)

    def test_the_warm_state_is_read_only_and_merged(self) -> None:
        body = mappings.invocations_ism_policy_body(hot_days=30, total_days=90)
        warm = next(s for s in body["policy"]["states"] if s["name"] == "warm")
        actions = {k for action in warm["actions"] for k in action}
        assert "read_only" in actions
        assert "force_merge" in actions

    def test_the_policy_targets_only_this_stream(self) -> None:
        """An over-broad ism_template would apply this lifecycle — including its
        delete — to unrelated indices."""
        body = mappings.invocations_ism_policy_body(hot_days=30, total_days=90)
        assert body["policy"]["ism_template"][0]["index_patterns"] == [mappings.INVOCATIONS_PATTERN]

    def test_deletion_is_documented_as_safe_because_the_export_exists(self) -> None:
        """The description is load-bearing: someone reading the policy in the
        console needs to know an index delete loses no history."""
        body = mappings.invocations_ism_policy_body(hot_days=30, total_days=90)
        description = body["policy"]["description"].lower()
        assert "iceberg" in description
        assert "continuously" in description or "durable" in description

    def test_the_delete_state_actually_deletes(self) -> None:
        body = mappings.invocations_ism_policy_body(hot_days=30, total_days=90)
        delete = next(s for s in body["policy"]["states"] if s["name"] == "delete")
        assert delete["actions"] == [{"delete": {}}]
