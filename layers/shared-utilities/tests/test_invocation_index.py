"""Tests for the domain-agnostic invocation index module.

The mapping here is a restatement of the conformed contract, so the properties worth
pinning are the ones that would let it drift from the contract or from the cold export —
and the ones that make a rollover stream actually roll over.

``TestItIsDomainAgnostic`` drives it with two prefixes, which is the evidence a second
domain supplies only a name.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from shared_utilities.invocation_index import (
    DEFAULT_ROLLOVER_SIZE,
    InvocationStreamNames,
    invocation_document_id,
    invocation_index_actions,
    invocation_index_mapping,
    invocation_index_template_body,
    invocation_ism_policy_body,
    invocation_to_document,
)

MODELS = InvocationStreamNames(prefix="ml-model-invocations")
AGENTS = InvocationStreamNames(prefix="ml-agent-invocations")


@dataclass
class _FakeFact:
    tenant_id: str = "t-1"
    invocation_id: str = "inv-1"
    row: dict[str, Any] = field(default_factory=dict)

    def as_row(self) -> dict[str, Any]:
        return dict(self.row)


def _ddb_record(sk: str = "INV#inv-1", event: str = "INSERT", seq: str = "1") -> dict:
    return {
        "eventName": event,
        "dynamodb": {
            "Keys": {"SK": {"S": sk}},
            "NewImage": {"tenant_id": {"S": "t-1"}},
            "SequenceNumber": seq,
        },
    }


class TestTheStreamNames:
    def test_every_name_derives_from_one_prefix(self) -> None:
        """Separate hand-written constants is how the write alias in the index settings
        comes to name a different stream than the ISM policy rolls over — which fails as
        "ISM cannot resolve a rollover target" and mentions neither name."""
        assert MODELS.initial_index == "ml-model-invocations-000001"
        assert MODELS.pattern == "ml-model-invocations-*"
        assert MODELS.write_alias == "ml-model-invocations-write"
        assert MODELS.read_alias == "ml-model-invocations-read"
        assert MODELS.template == "ml-model-invocations-template"
        assert MODELS.ism_policy() == "ml-model-invocations-v1"

    def test_the_read_and_write_aliases_differ(self) -> None:
        """A single alias pointing at every index cannot be a rollover target."""
        assert MODELS.read_alias != MODELS.write_alias

    def test_the_initial_index_matches_the_pattern(self) -> None:
        """Or the template never applies to it, and the first index in the stream is the
        one with a dynamic mapping."""
        assert MODELS.initial_index.startswith(MODELS.pattern.rstrip("*"))


class TestTheMapping:
    def test_it_is_strict(self) -> None:
        """An unknown field is a WRITE FAILURE, not a silent dynamic mapping. A dynamic
        mapping on a field whose type varies across domains is how one document's
        attributes.retries being a string makes every later numeric one unindexable."""
        assert invocation_index_mapping(MODELS)["mappings"]["dynamic"] == "strict"

    def test_the_rollover_alias_points_at_its_own_stream(self) -> None:
        mapping = invocation_index_mapping(AGENTS)
        assert (
            mapping["settings"]["index.plugins.index_state_management.rollover_alias"]
            == AGENTS.write_alias
        )

    def test_timestamps_are_real_dates(self) -> None:
        """Unlike the cold tier's varchar. This tier is written by the OpenSearch client
        rather than through an Athena CAST-from-string, and date histograms need a real
        date."""
        props = invocation_index_mapping(MODELS)["mappings"]["properties"]
        assert props["started_at"]["type"] == "date"
        assert props["completed_at"]["type"] == "date"

    def test_the_scope_is_a_keyword_not_text(self) -> None:
        """Filtered and aggregated on, never full-text searched — and an analyzed field
        would break an exact term filter on an id containing punctuation."""
        props = invocation_index_mapping(MODELS)["mappings"]["properties"]
        assert props["scope_id"]["type"] == "keyword"

    def test_the_error_message_is_analyzed(self) -> None:
        """An operator searches error text; a keyword would only match the whole message
        exactly."""
        props = invocation_index_mapping(MODELS)["mappings"]["properties"]
        assert props["error_message"]["type"] == "text"

    def test_cost_is_scaled_not_float(self) -> None:
        """A cheap invocation is around 1e-6 USD, and a float would accumulate error
        across millions of rows."""
        cost = invocation_index_mapping(MODELS)["mappings"]["properties"]["cost"]
        assert cost["properties"]["total_cost"]["type"] == "scaled_float"
        assert cost["properties"]["total_cost"]["scaling_factor"] == 1_000_000_000_000

    def test_cost_distinguishes_unpriced_from_free(self) -> None:
        """So a dashboard can EXCLUDE unpriced invocations rather than summing them as
        zero and reporting a discount that did not happen."""
        cost = invocation_index_mapping(MODELS)["mappings"]["properties"]["cost"]
        assert "status" in cost["properties"]

    def test_usage_fields_are_mapped_numerics(self) -> None:
        """An aggregation needs a mapped numeric type, which a flat object would not
        give."""
        usage = invocation_index_mapping(MODELS)["mappings"]["properties"]["usage"]
        assert usage["properties"]["input_tokens"]["type"] == "long"

    def test_open_ended_fields_are_flat_objects(self) -> None:
        """Queryable with one mapping entry, and unable to create fields — which matters
        for attributes, whose keys are deliberately per-domain."""
        props = invocation_index_mapping(MODELS)["mappings"]["properties"]
        assert props["attributes"]["type"] == "flat_object"
        assert props["caller_context"]["type"] == "flat_object"

    def test_the_domain_is_indexed_even_though_a_stream_holds_one(self) -> None:
        """The document shape is the conformed contract, so a reader that filters on
        domain works unchanged if these streams are ever consolidated."""
        assert "domain" in invocation_index_mapping(MODELS)["mappings"]["properties"]


class TestTheTemplate:
    def test_it_covers_the_whole_stream(self) -> None:
        """The only way to guarantee the strict mapping is on every index in the stream
        rather than just the first — ISM rollover creates indices too."""
        body = invocation_index_template_body(MODELS)
        assert body["index_patterns"] == [MODELS.pattern]

    def test_it_carries_the_mapping_and_settings(self) -> None:
        body = invocation_index_template_body(MODELS)
        assert body["template"]["mappings"]["dynamic"] == "strict"
        assert "index.refresh_interval" in body["template"]["settings"]


class TestTheIsmPolicy:
    def test_an_impossible_window_is_refused(self) -> None:
        """total_days <= hot_days would delete the index before it ever reached warm,
        which reads as "warm is configured" while nothing is ever warm."""
        with pytest.raises(ValueError, match="must exceed"):
            invocation_ism_policy_body(MODELS, hot_days=30, total_days=30)

    def test_the_windows_come_from_the_caller(self) -> None:
        """So dev can run short windows where production keeps months, without a code
        change."""
        policy = invocation_ism_policy_body(MODELS, hot_days=7, total_days=30)["policy"]
        hot = next(s for s in policy["states"] if s["name"] == "hot")
        assert hot["actions"][0]["rollover"]["min_index_age"] == "7d"

    def test_it_is_scoped_to_its_own_pattern(self) -> None:
        """An over-broad ism_template would apply this lifecycle — including its DELETE —
        to unrelated indices."""
        policy = invocation_ism_policy_body(AGENTS, hot_days=30, total_days=90)["policy"]
        assert policy["ism_template"][0]["index_patterns"] == [AGENTS.pattern]

    def test_the_warm_state_is_read_only_and_merged(self) -> None:
        """Nothing writes to an index that old — the completion follows the start within
        seconds — and merging to one segment makes the aggregations cheaper."""
        policy = invocation_ism_policy_body(MODELS, hot_days=30, total_days=90)["policy"]
        warm = next(s for s in policy["states"] if s["name"] == "warm")
        actions = [next(iter(a)) for a in warm["actions"]]
        assert "read_only" in actions
        assert "force_merge" in actions

    def test_it_ends_in_deletion(self) -> None:
        """Safe ONLY because the Iceberg export already holds the row, written
        continuously from the same stream rather than at TTL expiry."""
        policy = invocation_ism_policy_body(MODELS, hot_days=30, total_days=90)["policy"]
        assert any(s["name"] == "delete" for s in policy["states"])

    def test_the_rollover_size_is_overridable(self) -> None:
        policy = invocation_ism_policy_body(
            MODELS, hot_days=30, total_days=90, rollover_size="1gb"
        )["policy"]
        hot = next(s for s in policy["states"] if s["name"] == "hot")
        assert hot["actions"][0]["rollover"]["min_primary_shard_size"] == "1gb"

    def test_the_default_size_is_modest(self) -> None:
        """An index that never reaches 30 GiB would roll only on age, making the size
        condition decorative."""
        assert DEFAULT_ROLLOVER_SIZE == "10gb"


class TestTheDocument:
    def test_the_log_pointer_is_snake_cased(self) -> None:
        """The contract emits the API spelling because that shape is returned to clients;
        the index uses snake_case like every other field, and reconciling the two in one
        place beats a mapping full of camelCase outliers."""
        fact = _FakeFact(
            row={
                "invocation_id": "inv-1",
                "log_ref": {"bucket": "b", "key": "k", "sizeBytes": 9, "contentType": "text/plain"},
            }
        )
        document = invocation_to_document(fact)
        assert document["log_ref"] == {
            "bucket": "b",
            "key": "k",
            "size_bytes": 9,
            "content_type": "text/plain",
        }

    def test_no_log_pointer_means_no_field(self) -> None:
        """Rather than an empty object, which would read as "there is a log" to any
        caller checking for presence."""
        assert "log_ref" not in invocation_to_document(_FakeFact(row={"invocation_id": "i"}))

    def test_everything_else_passes_through(self) -> None:
        """The document IS the contract's row; transforming it here would be a second
        interpretation of the contract."""
        fact = _FakeFact(row={"status": "SUCCEEDED", "usage": {"input_tokens": 5}})
        document = invocation_to_document(fact)
        assert document["status"] == "SUCCEEDED"
        assert document["usage"] == {"input_tokens": 5}

    def test_the_id_makes_a_completion_overwrite_the_start(self) -> None:
        """Without this the list would show two rows for every invocation — one
        perpetually in progress."""
        start = _FakeFact(invocation_id="inv-1")
        completion = _FakeFact(invocation_id="inv-1")
        assert invocation_document_id(start) == invocation_document_id(completion)

    def test_the_id_is_tenant_scoped(self) -> None:
        assert invocation_document_id(_FakeFact(tenant_id="t-2")).startswith("t-2#")


class TestTheActionBuilder:
    def _build(self, records, **kw):
        return invocation_index_actions(
            records,
            index=kw.get("index", "ml-model-invocations-write"),
            sk_prefix=kw.get("sk_prefix", "INV#"),
            to_fact=kw.get("to_fact", lambda item: _FakeFact(row={"invocation_id": "inv-1"})),
            deserialize=lambda image: image,
            on_error=kw.get("on_error"),
        )

    def test_it_indexes_an_invocation_row(self) -> None:
        actions, failures = self._build([_ddb_record()])
        assert len(actions) == 1
        assert actions[0]["_op_type"] == "index"
        assert failures == []

    @pytest.mark.parametrize("sk", ["AGENT#a-1", "SESSION#s-1", "JOB#j-1"])
    def test_it_ignores_other_row_types(self, sk: str) -> None:
        """A shared table also holds definitions, revisions and sessions."""
        actions, _ = self._build([_ddb_record(sk=sk)])
        assert actions == []

    def test_it_ignores_removals(self) -> None:
        """A REMOVE at TTL expiry must not re-index a record being aged out."""
        actions, _ = self._build([_ddb_record(event="REMOVE")])
        assert actions == []

    def test_an_unprojectable_record_is_isolated(self) -> None:
        """A record that cannot be projected never will, so retrying it blocks every
        later record behind it until the stream window expires."""
        seen: list[str] = []

        def _boom(_item):
            raise ValueError("nope")

        actions, failures = self._build(
            [_ddb_record(seq="7")], to_fact=_boom, on_error=lambda seq, _exc: seen.append(seq)
        )
        assert actions == []
        assert failures == [{"itemIdentifier": "7"}]
        assert seen == ["7"]

    def test_one_bad_record_does_not_lose_the_good_ones(self) -> None:
        calls = {"n": 0}

        def _every_other(_item):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ValueError("nope")
            return _FakeFact(row={"invocation_id": "inv-2"})

        actions, failures = self._build(
            [_ddb_record(seq="1"), _ddb_record(seq="2")], to_fact=_every_other
        )
        assert len(actions) == 1
        assert len(failures) == 1


class TestItIsDomainAgnostic:
    """A second domain supplies only a name."""

    def test_two_domains_get_separate_streams(self) -> None:
        """Per the owner's directive that OpenSearch indexes are per domain. Sharing
        would also make one domain's write volume determine the other's rollover
        point."""
        assert MODELS.pattern != AGENTS.pattern
        assert MODELS.write_alias != AGENTS.write_alias

    def test_the_mapping_is_identical_apart_from_the_alias(self) -> None:
        """Because it restates the conformed contract, which does not vary by domain."""
        models = invocation_index_mapping(MODELS)
        agents = invocation_index_mapping(AGENTS)
        assert models["mappings"] == agents["mappings"]
        assert models["settings"] != agents["settings"]  # only the rollover alias differs

    def test_each_policy_only_governs_its_own_indices(self) -> None:
        """The failure this prevents is one domain's DELETE state aging out another's."""
        models = invocation_ism_policy_body(MODELS, hot_days=30, total_days=90)
        agents = invocation_ism_policy_body(AGENTS, hot_days=30, total_days=90)
        assert (
            models["policy"]["ism_template"][0]["index_patterns"]
            != agents["policy"]["ism_template"][0]["index_patterns"]
        )

    def test_the_label_appears_in_the_description(self) -> None:
        """So an operator reading the ISM list can tell which stream a policy governs."""
        body = invocation_ism_policy_body(
            AGENTS, hot_days=30, total_days=90, label="Agent invocation"
        )
        assert "Agent invocation" in body["policy"]["description"]
