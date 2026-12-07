"""``settings.state`` and node state declarations (PIPE_038, PIPE_040, PIPE_049 - PIPE_051)."""

from __future__ import annotations

import pytest
from domain.models import ExecutionPattern, NodeCategory, NodeConfig
from domain.state_settings import parse_state_settings, upgrade_problems
from domain.validation import (
    state_advisories,
    validate_pipeline_configuration,
    validate_state_declarations,
    validate_state_settings,
)


def _node(instance_id: str, node_type: str, alias: str, **config) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=NodeCategory.DATA_TRANSFORMATION,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration=config,
    )


STATEFUL = {
    "state": {
        "pipeline": [
            {"slot": "hour", "access": "read_write"},
            {"slot": "names", "access": "read"},
        ],
        "step": {"access": "read_write", "schema_version": 1},
    }
}


class TestParse:
    def test_camel_case_block_with_defaults(self):
        state, problems = parse_state_settings(
            {
                "partitions": 8,
                "groupKey": "{{trigger.subject.assetId}}",
                "groupKeyByOrigin": {"schedule": None},
                "singleFlight": True,
                "scopes": {"pipeline": {}, "step": {"ttlDays": 7}},
            }
        )
        assert problems == []
        assert state is not None
        assert (state.epoch, state.partitions, state.single_flight) == (1, 8, True)
        assert state.scopes["pipeline"].ttl_days == 30
        assert state.scopes["pipeline"].max_document_bytes == 4 * 1024 * 1024
        assert state.scopes["step"].ttl_days == 7
        assert state.group_key_by_origin == {"schedule": None}
        assert state.grouped

    def test_stored_snake_case_round_trips(self):
        state, _ = parse_state_settings({"groupKey": "{{trigger.params.source_asset_id}}"})
        again, problems = parse_state_settings(state)
        assert problems == [] and again == state

    @pytest.mark.parametrize(
        ("raw", "fragment"),
        [
            ({"exports": []}, "exports is not a known field"),
            ({"reads": []}, "reads is not a known field"),
            ({"partitions": 17}, "partitions"),
            ({"partitions": 0}, "partitions"),
            ({"epoch": 0}, "epoch"),
            ({"groupKey": "{{nodes.x.output.id}}"}, "not a trigger reference"),
            ({"groupKey": "{{trigger.config.x}}"}, "may read only"),
            ({"groupKey": "literal"}, "no {{trigger.*}} reference"),
            ({"groupKey": "{{trigger.subject.assetId"}, "unbalanced"),
            ({"groupKey": "x" * 513}, "longer than 512"),
            ({"groupKeyByOrigin": {"cron": None}}, "not a start origin kind"),
            ({"scopes": {"trigger": {}}}, "not a state scope"),
            ({"scopes": {"pipeline": {"ttlDays": 2000}}}, "ttlDays"),
            ({"scopes": {"pipeline": {"maxDocumentBytes": 10}}}, "maxDocumentBytes"),
            ({"scopes": {"pipeline": {"bogus": 1}}}, "bogus is not a known field"),
            ({"singleFlight": "yes"}, "singleFlight"),
            ({"coalesce": {"eventTypes": ["AssetMetadataUpdated"]}}, "needs settings.state"),
            ({"singleFlight": True, "coalesce": {"eventTypes": []}}, "non-empty list"),
            ({"singleFlight": True, "coalesce": {"eventTypes": [""]}}, "non-empty strings"),
            ({"singleFlight": True, "coalesce": {"types": ["X"]}}, "types is not a known"),
            ({"singleFlight": True, "coalesce": "X"}, "must be an object"),
        ],
    )
    def test_refusals(self, raw, fragment):
        state, problems = parse_state_settings(raw)
        assert state is None
        assert any(fragment in p for p in problems), problems

    def test_coalesce_parses_and_round_trips(self):
        state, problems = parse_state_settings(
            {"singleFlight": True, "coalesce": {"eventTypes": ["AssetMetadataUpdated"]}}
        )
        assert problems == [] and state is not None
        assert state.coalesce_event_types == ["AssetMetadataUpdated"]
        again, problems = parse_state_settings(state)
        assert problems == [] and again == state

    def test_coalesce_round_trips_through_the_get_shape(self):
        """GET /pipelines/{id} camelCases the stored block; a save of it must parse."""
        state, _ = parse_state_settings(
            {"singleFlight": True, "coalesce": {"eventTypes": ["AssetMetadataUpdated"]}}
        )
        assert state is not None
        fetched = {"singleFlight": True, "coalesceEventTypes": ["AssetMetadataUpdated"]}
        again, problems = parse_state_settings(fetched)
        assert problems == [] and again == state

    def test_overflow_ttl_rule_follows_the_bucket_expiration(self):
        # 90-day bucket: a 100-day scope that may overflow is refused, an inline one is not.
        _, problems = parse_state_settings({"scopes": {"pipeline": {"ttlDays": 100}}})
        assert any("must stay inline" in p for p in problems)
        state, problems = parse_state_settings(
            {"scopes": {"pipeline": {"ttlDays": 1095, "maxDocumentBytes": 131072}}}
        )
        assert problems == [] and state is not None
        # A shorter bucket expiration tightens the limit.
        _, problems = parse_state_settings(
            {"scopes": {"pipeline": {"ttlDays": 30}}}, data_expiration_days=30
        )
        assert any("must stay inline" in p for p in problems)


class TestUpgrade:
    def test_epoch_may_only_rise(self):
        state, _ = parse_state_settings({"epoch": 1})
        assert upgrade_problems(state, deployed_epoch=2, deployed_partitions=1)

    def test_partitions_change_needs_an_epoch_raise(self):
        state, _ = parse_state_settings({"partitions": 8})
        assert upgrade_problems(state, deployed_epoch=1, deployed_partitions=1)
        raised, _ = parse_state_settings({"partitions": 8, "epoch": 2})
        assert upgrade_problems(raised, deployed_epoch=1, deployed_partitions=1) == []

    def test_no_deployed_state_means_anything_goes(self):
        state, _ = parse_state_settings({"partitions": 16})
        assert upgrade_problems(state, deployed_epoch=0, deployed_partitions=0) == []

    def test_reported_as_pipe_036(self):
        result, parsed = validate_state_settings(
            {"partitions": 4}, data_expiration_days=90, deployed_epoch=1, deployed_partitions=1
        )
        assert parsed is None
        assert [e.code for e in result.errors] == ["PIPE_049"]


#: A node whose only state is an optional pipeline slot (it works without memory).
OPTIONAL_ONLY = {
    "state": {"pipeline": [{"slot": "names", "access": "read_write", "optional": True}]}
}


class TestDeclarations:
    def test_state_node_without_settings_state_is_refused(self):
        nodes = [_node("n_1", "stateful", "advance")]
        result = validate_state_declarations(nodes, None, {"stateful": STATEFUL})
        assert [e.code for e in result.errors] == ["PIPE_050"]
        assert result.errors[0].instance_id == "n_1"

    def test_optional_slot_without_settings_state_is_valid(self):
        nodes = [_node("n_1", "optional", "collect")]
        assert validate_state_declarations(nodes, None, {"optional": OPTIONAL_ONLY}).is_valid

    def test_required_slot_without_settings_state_is_still_refused(self):
        required = {"state": {"pipeline": [{"slot": "names", "access": "read_write"}]}}
        nodes = [_node("n_1", "required", "collect")]
        result = validate_state_declarations(nodes, None, {"required": required})
        assert [e.code for e in result.errors] == ["PIPE_050"]
        assert "(pipeline)" in result.errors[0].message

    def test_optional_slot_without_the_pipeline_scope_is_valid(self):
        state, _ = parse_state_settings({"scopes": {"step": {}}})
        nodes = [_node("n_1", "optional", "collect")]
        assert validate_state_declarations(nodes, state, {"optional": OPTIONAL_ONLY}).is_valid

    def test_optional_slot_does_not_excuse_another_required_scope(self):
        mixed = {
            "state": {
                "pipeline": [{"slot": "names", "access": "read", "optional": True}],
                "step": {"access": "read_write"},
            }
        }
        nodes = [_node("n_1", "mixed", "advance")]
        result = validate_state_declarations(nodes, None, {"mixed": mixed})
        assert [e.code for e in result.errors] == ["PIPE_050"]
        assert "(step)" in result.errors[0].message

    def test_optional_slot_mapping_is_still_checked_without_state(self):
        nodes = [_node("n_1", "optional", "collect", state_documents={"names": "Bad Name"})]
        result = validate_state_declarations(nodes, None, {"optional": OPTIONAL_ONLY})
        assert [e.code for e in result.errors] == ["PIPE_038"]

    def test_full_validation_saves_an_optional_node_without_state(self):
        nodes = [_node("n_1", "optional", "collect")]
        result = validate_pipeline_configuration(
            nodes,
            [],
            "stateless pipeline",
            node_definitions={"optional": OPTIONAL_ONLY},
            state_settings=None,
        )
        assert not [e for e in result.errors if e.code in ("PIPE_050", "PIPE_038")]

    def test_undeclared_scope_is_refused(self):
        state, _ = parse_state_settings({"scopes": {"pipeline": {}}})
        nodes = [_node("n_1", "stateful", "advance")]
        result = validate_state_declarations(nodes, state, {"stateful": STATEFUL})
        assert [e.code for e in result.errors] == ["PIPE_050"]
        assert "step" in result.errors[0].message

    def test_trigger_scope_needs_no_entry(self):
        state, _ = parse_state_settings({"scopes": {}})
        definitions = {"reader": {"state": {"trigger": {"access": "read"}}}}
        nodes = [_node("n_1", "reader", "reader")]
        assert validate_state_declarations(nodes, state, definitions).is_valid

    def test_state_documents_mapping(self):
        state, _ = parse_state_settings({"scopes": {"pipeline": {}, "step": {}}})
        nodes = [
            _node("n_1", "stateful", "a", state_documents={"hour": "hour-doc"}),
            _node("n_2", "stateful", "b", state_documents={"other": "x"}),
            _node("n_3", "stateful", "c", state_documents={"hour": "Bad Name"}),
            _node("n_4", "plain", "d", state_documents={"hour": "x"}),
        ]
        result = validate_state_declarations(
            nodes, state, {"stateful": STATEFUL, "plain": {"state": {}}}
        )
        assert [(e.code, e.instance_id) for e in result.errors] == [
            ("PIPE_038", "n_2"),
            ("PIPE_038", "n_3"),
            ("PIPE_038", "n_4"),
        ]

    def test_full_validation_reports_the_state_codes(self):
        nodes = [_node("n_1", "stateful", "advance")]
        result = validate_pipeline_configuration(
            nodes,
            [],
            "state pipeline",
            node_definitions={"stateful": STATEFUL},
            state_settings={"partitions": 99},
        )
        assert "PIPE_049" in [e.code for e in result.errors]


class TestAdvisories:
    def test_shared_writable_document_and_reuse(self):
        definitions = {
            "stateful": {**STATEFUL, "reuse": {"allow_reuse": True}},
        }
        nodes = [
            _node("n_1", "stateful", "first"),
            _node("n_2", "stateful", "second", state_documents={"hour": "hour"}),
        ]
        codes = sorted(e.code for e in state_advisories(nodes, definitions).errors)
        assert codes == ["PIPE_040", "PIPE_040", "PIPE_051"]

    def test_distinct_documents_do_not_warn(self):
        nodes = [
            _node("n_1", "stateful", "first"),
            _node("n_2", "stateful", "second", state_documents={"hour": "other"}),
        ]
        assert state_advisories(nodes, {"stateful": STATEFUL}).errors == []
