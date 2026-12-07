"""The cost warm tier is explicitly mapped and its lifecycle is configured.

Why these are worth pinning:

- A dynamically-mapped cost index infers ``amount`` from whichever fact arrives
  first. If that is an unpriced null or an integer zero, the field is mapped
  wrong and every aggregation afterwards is broken or silently truncating —
  which reads as "the numbers moved" rather than as an error.
- ``cost_status`` must be indexed, or a dashboard cannot EXCLUDE unpriced facts
  and will sum them as zero, reporting a discount that did not happen.
- The lifecycle durations must come from config. A constant here would be the
  same mistake as a hardcoded price.

"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_MAPPINGS = Path(__file__).resolve().parents[3] / "src" / "agents" / "infra" / "cost_mappings.py"


@pytest.fixture(scope="module")
def mappings():
    """Load by path under a unique name, not via sys.path.

    The agents domain has several modules whose bare names collide with other
    domains' (and with the API's own ``handler``), so inserting a source
    directory onto sys.path breaks whatever imports next in the same process.
    """
    spec = importlib.util.spec_from_file_location("agents_cost_mappings_test", _MAPPINGS)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    try:
        yield module
    finally:
        sys.modules.pop(spec.name, None)


class TestMappingIsExplicit:
    def test_the_mapping_is_strict(self, mappings) -> None:
        """An unexpected field is a bug worth surfacing, not something to guess a
        type for."""
        assert mappings.COST_MAPPING["mappings"]["dynamic"] == "strict"

    def test_amount_is_a_scaled_float_at_the_storage_precision(self, mappings) -> None:
        """A double accumulates binary error across millions of rows; the scaling
        factor matches the 12-decimal contract in shared_utilities.cost, so the
        smallest recordable amount does not round to zero."""
        amount = mappings.COST_MAPPING["mappings"]["properties"]["amount"]
        assert amount["type"] == "scaled_float"
        assert amount["scaling_factor"] == 1_000_000_000_000

    def test_cost_status_is_indexed(self, mappings) -> None:
        """So a dashboard can exclude unpriced facts rather than summing them as
        zero and reporting a discount that never happened."""
        assert mappings.COST_MAPPING["mappings"]["properties"]["cost_status"]["type"] == "keyword"

    def test_attribution_fields_are_keywords_not_text(self, mappings) -> None:
        """Every one of these is filtered and grouped on, never full-text
        searched. Analyzed text would break exact-match term filters."""
        properties = mappings.COST_MAPPING["mappings"]["properties"]
        for field in (
            "agent_id",
            "session_id",
            "turn_id",
            "invocation_id",
            "pipeline_id",
            "node_id",
            "execution_id",
            "prompt_id",
            "dimension",
            "resource_id",
            "tenant_id",
        ):
            assert properties[field]["type"] == "keyword", field

    def test_dates_are_dates(self, mappings) -> None:
        properties = mappings.COST_MAPPING["mappings"]["properties"]
        assert properties["occurred_at"]["type"] == "date"
        assert properties["rate_effective_from"]["type"] == "date"

    def test_quantities_are_separate_fields_per_dimension(self, mappings) -> None:
        """A dimension that does not carry a quantity leaves the field absent,
        which is only possible because they are distinct fields rather than one
        polymorphic value."""
        properties = mappings.COST_MAPPING["mappings"]["properties"]
        assert properties["input_tokens"]["type"] == "long"
        assert properties["vcpu_seconds"]["type"] == "double"
        assert properties["unit_count"]["type"] == "long"


class TestTemplateCoversEveryCreationPath:
    def test_the_template_matches_the_stream_pattern(self, mappings) -> None:
        body = mappings.cost_index_template_body()
        assert body["index_patterns"] == [mappings.COST_PATTERN]

    def test_the_template_carries_the_strict_mapping(self, mappings) -> None:
        """Applied on ANY creation — rollover, deploy provisioning, or
        auto-create from a document write."""
        body = mappings.cost_index_template_body()
        assert body["template"]["mappings"]["dynamic"] == "strict"

    def test_the_rollover_alias_is_set_in_settings(self, mappings) -> None:
        """ISM rollover cannot resolve a target without it."""
        settings = mappings.COST_MAPPING["settings"]
        assert (
            settings["index.plugins.index_state_management.rollover_alias"]
            == mappings.COST_WRITE_ALIAS
        )


class TestLifecycleIsConfigured:
    def test_durations_come_from_the_caller(self, mappings) -> None:
        body = mappings.cost_ism_policy_body(hot_days=7, total_days=30)
        states = {state["name"]: state for state in body["policy"]["states"]}
        assert states["hot"]["actions"][0]["rollover"]["min_index_age"] == "7d"
        assert states["warm"]["transitions"][0]["conditions"]["min_index_age"] == "30d"

    def test_a_different_environment_gets_a_different_policy(self, mappings) -> None:
        """Dev keeps days where production keeps months — the whole point of not
        baking these in."""
        dev = mappings.cost_ism_policy_body(hot_days=3, total_days=14)
        prod = mappings.cost_ism_policy_body(hot_days=30, total_days=365)
        assert dev != prod

    def test_the_warm_state_is_read_only_and_merged(self, mappings) -> None:
        """A cost fact is immutable once written, so read-only costs nothing and
        force_merge makes the aggregations this tier exists for cheaper."""
        body = mappings.cost_ism_policy_body(hot_days=30, total_days=90)
        warm = next(s for s in body["policy"]["states"] if s["name"] == "warm")
        actions = json_keys(warm["actions"])
        assert "read_only" in actions
        assert "force_merge" in actions

    def test_a_window_that_cannot_exist_is_rejected(self, mappings) -> None:
        """total <= hot would delete the index before it ever reached warm."""
        with pytest.raises(ValueError, match="must exceed"):
            mappings.cost_ism_policy_body(hot_days=30, total_days=30)
        with pytest.raises(ValueError, match="must exceed"):
            mappings.cost_ism_policy_body(hot_days=30, total_days=7)

    def test_the_policy_targets_only_the_cost_stream(self, mappings) -> None:
        """An over-broad ism_template would apply this lifecycle to unrelated
        indexes and start deleting them."""
        body = mappings.cost_ism_policy_body(hot_days=30, total_days=90)
        assert body["policy"]["ism_template"][0]["index_patterns"] == [mappings.COST_PATTERN]

    def test_deletion_is_documented_as_safe_because_cold_exists(self, mappings) -> None:
        """The description is load-bearing: someone reading the policy in the
        console needs to know deleting this index loses no cost history."""
        body = mappings.cost_ism_policy_body(hot_days=30, total_days=90)
        description = body["policy"]["description"].lower()
        assert "iceberg" in description or "durable" in description


def json_keys(actions: list[dict]) -> set[str]:
    return {key for action in actions for key in action}


class TestAttributionKeysAgreeAcrossAllThreeTiers:
    """The constraint that made adding ``invocation_id`` a coordinated change.

    An attribution key lives in three places at once:

    * ``_CALLER_CONTEXT_KEYS`` in the shared cost contract — write-time validation;
    * the warm OpenSearch mapping, which is ``dynamic: strict``;
    * the archiver's flattened cold-tier columns.

    Strict mapping does not DROP an undeclared field, it REJECTS the document — so
    a key present in the contract but missing from the mapping loses facts rather
    than losing attribution. That is not theoretical: sending ``invocation_id``
    before the mapping existed returned HTTP 400 and cost a turn its spend record.

    These tests fail on the next key someone adds to one tier and forgets in
    another, which is the only way this stays consistent.
    """

    #: Contract keys that are deliberately NOT projected into the warm/cold tiers.
    #: ``runtime_arn`` and ``agent_version`` are provenance carried on the hot item
    #: for debugging, not dimensions anything groups or filters by.
    _HOT_ONLY = frozenset({"runtime_arn", "agent_version"})

    #: Keys belonging to the PIPELINES domain's attribution, not this one. They are
    #: in the shared contract (any domain may use them) and in this domain's warm
    #: mapping (the warm query shape is shared), but an agents cost fact never
    #: populates them, so a column here would be permanently empty. Asserting them
    #: would be asserting an aspiration.
    _OTHER_DOMAINS = frozenset({"pipeline_id", "node_id", "execution_id", "prompt_id"})

    #: What this domain's cost route can actually set — see
    #: ``backend/src/agents/api/routes/cost.py``. These are the ones that must
    #: agree across all three tiers.
    _AGENTS_ATTRIBUTION = frozenset({"agent_id", "session_id", "turn_id", "invocation_id"})

    @staticmethod
    def _contract_keys() -> frozenset[str]:
        from shared_utilities.cost import _CALLER_CONTEXT_KEYS

        return frozenset(_CALLER_CONTEXT_KEYS)

    def test_the_agents_attribution_set_is_all_contract_keys(self) -> None:
        # So a key added to the contract and used by this domain cannot be left out
        # of the set the two tests below check.
        unaccounted = sorted(
            self._contract_keys() - self._HOT_ONLY - self._OTHER_DOMAINS - self._AGENTS_ATTRIBUTION
        )
        assert unaccounted == [], (
            f"new caller-context key(s) {unaccounted} are classified nowhere. Add them "
            "to _AGENTS_ATTRIBUTION (and to the warm mapping + cold columns), or to "
            "_OTHER_DOMAINS / _HOT_ONLY with a reason."
        )

    def test_every_projected_contract_key_is_in_the_strict_warm_mapping(self, mappings) -> None:
        properties = mappings.COST_MAPPING["mappings"]["properties"]
        missing = sorted((self._contract_keys() - self._HOT_ONLY) - set(properties))
        assert missing == [], (
            f"caller-context keys missing from the STRICT warm mapping: {missing}. "
            "A document carrying one of these is REJECTED, so the fact is lost."
        )

    def test_every_agents_attribution_key_is_a_cold_column(self) -> None:
        import importlib.util
        from pathlib import Path

        path = Path(__file__).resolve().parents[3] / "src" / "agents" / "infra" / "cold_mappings.py"
        spec = importlib.util.spec_from_file_location("agents_cold_mappings", path)
        assert spec and spec.loader
        cold = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cold)

        missing = sorted(self._AGENTS_ATTRIBUTION - set(cold.COST_FACTS_COLUMN_TYPES))
        assert missing == [], (
            f"agents attribution keys missing from the cold columns: {missing}. The "
            "invocation record expires on a 30-day TTL, so a key absent here is "
            "attribution that cannot be recovered for older history."
        )

    def test_the_archiver_actually_writes_them(self) -> None:
        """A declared column nothing populates is an empty column.

        The cold row is built by hand in the archiver, so a new column needs a line
        there too — and the failure mode is silent: the MERGE succeeds and the
        column is NULL for every row.
        """
        from pathlib import Path

        source = (
            Path(__file__).resolve().parents[3]
            / "src"
            / "agents"
            / "workers"
            / "cost_fact_archiver"
            / "handler.py"
        ).read_text()
        for key in sorted(self._AGENTS_ATTRIBUTION):
            assert f'"{key}": caller.get("{key}"' in source, (
                f"the archiver declares {key!r} as a cold column but never writes it"
            )

    def test_invocation_id_specifically_is_present_in_all_three(self, mappings) -> None:
        # Named explicitly because this is the key the coordination requirement was
        # discovered on.
        assert "invocation_id" in self._contract_keys()
        assert mappings.COST_MAPPING["mappings"]["properties"]["invocation_id"] == {
            "type": "keyword"
        }
