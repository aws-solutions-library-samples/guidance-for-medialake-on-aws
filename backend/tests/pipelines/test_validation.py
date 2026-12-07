"""Unit tests for pipeline domain validation.

Example-based tests for cycle detection, connection type compatibility,
name validation, max nodes/edges enforcement, trigger incoming edge rejection,
and combined validation via validate_pipeline_configuration().

"""

from __future__ import annotations

import pytest
from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig
from domain.validation import (
    normalize_pipeline_name,
    validate_graph,
    validate_pipeline_configuration,
    validate_pipeline_name,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _node(
    instance_id: str, category: NodeCategory = NodeCategory.MEDIA_PROCESSING, alias: str = ""
) -> NodeConfig:
    """Create a minimal NodeConfig for testing."""
    return NodeConfig(
        instance_id=instance_id,
        node_type=f"test-{category.value}",
        alias=alias or instance_id,
        category=category,
        execution_pattern=ExecutionPattern.LAMBDA,
    )


def _edge(source: str, target: str, data_type: str = "video", edge_id: str = "") -> EdgeConfig:
    """Create a minimal EdgeConfig for testing."""
    return EdgeConfig(
        id=edge_id or f"e_{source}_{target}",
        source=source,
        source_handle="output",
        target=target,
        target_handle="input",
        data_type=data_type,
    )


# ---------------------------------------------------------------------------
# Name validation
# ---------------------------------------------------------------------------


class TestValidatePipelineName:
    def test_valid_name(self):
        result = validate_pipeline_name("my-pipeline_01")
        assert result.is_valid

    def test_single_char_name(self):
        result = validate_pipeline_name("a")
        assert result.is_valid

    def test_max_length_name(self):
        result = validate_pipeline_name("a" * 128)
        assert result.is_valid

    def test_empty_name(self):
        result = validate_pipeline_name("")
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_004"

    def test_too_long_name(self):
        result = validate_pipeline_name("a" * 129)
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_004"

    def test_leading_symbol_allowed(self):
        assert validate_pipeline_name("-leading hyphen").is_valid

    def test_spaces_allowed(self):
        assert validate_pipeline_name("has spaces").is_valid

    def test_special_chars_allowed(self):
        assert validate_pipeline_name("Sports Review: Q3 (v2) & more!").is_valid

    def test_unicode_allowed(self):
        assert validate_pipeline_name("Café Übersicht — ニュース 🎬").is_valid

    def test_whitespace_only_rejected(self):
        result = validate_pipeline_name("   \t ")
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_004"

    def test_symbols_only_rejected(self):
        result = validate_pipeline_name("!!! ---")
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_004"

    @pytest.mark.parametrize(
        "name",
        [
            "tab\x00null",  # control
            "bell\x07",  # control
            "zero\u200bwidth",  # zero-width space (Cf)
            "bidi\u202eoverride",  # right-to-left override (Cf)
            "private\ue000use",  # private use (Co)
        ],
    )
    def test_control_and_invisible_chars_rejected(self, name):
        result = validate_pipeline_name(name)
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_004"

    def test_length_measured_after_normalization(self):
        # 128 visible chars padded with whitespace is still within the limit.
        assert validate_pipeline_name("  " + "a" * 128 + "  ").is_valid


class TestNormalizePipelineName:
    def test_trims_and_collapses_whitespace(self):
        assert normalize_pipeline_name("  My \t\n Pipeline  ") == "My Pipeline"

    def test_line_separators_become_spaces(self):
        assert normalize_pipeline_name("line\u2028sep\u2029end") == "line sep end"

    def test_nfc_composes(self):
        decomposed = "Cafe\u0301"  # "e" + combining acute
        assert normalize_pipeline_name(decomposed) == "Caf\u00e9"

    def test_empty(self):
        assert normalize_pipeline_name("") == ""

    def test_idempotent(self):
        once = normalize_pipeline_name("  A  b\u0301  ")
        assert normalize_pipeline_name(once) == once


# ---------------------------------------------------------------------------
# Cycle detection (PIPE_006)
# ---------------------------------------------------------------------------


class TestCycleDetection:
    def test_linear_dag_no_cycle(self):
        """A → B → C is a valid DAG."""
        nodes = [_node("a"), _node("b"), _node("c")]
        edges = [_edge("a", "b"), _edge("b", "c")]
        result = validate_graph(nodes, edges)
        assert result.is_valid

    def test_simple_cycle(self):
        """A → B → A is a cycle."""
        nodes = [_node("a"), _node("b")]
        edges = [_edge("a", "b"), _edge("b", "a")]
        result = validate_graph(nodes, edges)
        assert not result.is_valid
        codes = [e.code for e in result.errors]
        assert "PIPE_006" in codes

    def test_self_loop(self):
        """A → A is a self-loop cycle."""
        nodes = [_node("a")]
        edges = [_edge("a", "a")]
        result = validate_graph(nodes, edges)
        assert not result.is_valid
        codes = [e.code for e in result.errors]
        assert "PIPE_006" in codes

    def test_complex_cycle(self):
        """A → B → C → A is a 3-node cycle."""
        nodes = [_node("a"), _node("b"), _node("c")]
        edges = [_edge("a", "b"), _edge("b", "c"), _edge("c", "a")]
        result = validate_graph(nodes, edges)
        assert not result.is_valid
        codes = [e.code for e in result.errors]
        assert "PIPE_006" in codes

    def test_diamond_dag_no_cycle(self):
        """A → B, A → C, B → D, C → D is a valid diamond DAG."""
        nodes = [_node("a"), _node("b"), _node("c"), _node("d")]
        edges = [_edge("a", "b"), _edge("a", "c"), _edge("b", "d"), _edge("c", "d")]
        result = validate_graph(nodes, edges)
        assert result.is_valid

    def test_empty_graph(self):
        result = validate_graph([], [])
        assert result.is_valid


# ---------------------------------------------------------------------------
# Connection type compatibility (PIPE_007)
# ---------------------------------------------------------------------------


class TestConnectionTypeCompatibility:
    def test_any_type_always_compatible(self):
        nodes = [_node("a"), _node("b")]
        edges = [_edge("a", "b", data_type="any")]
        result = validate_graph(nodes, edges)
        assert result.is_valid

    def test_video_type_compatible(self):
        nodes = [_node("a"), _node("b")]
        edges = [_edge("a", "b", data_type="video")]
        result = validate_graph(nodes, edges)
        assert result.is_valid

    def test_unrecognized_type_incompatible(self):
        """A data type not in COMPATIBLE_DATA_TYPES should fail for non-universal categories."""
        nodes = [
            _node("a", category=NodeCategory.MEDIA_PROCESSING),
            _node("b", category=NodeCategory.MEDIA_PROCESSING),
        ]
        edges = [_edge("a", "b", data_type="unknown_type")]
        result = validate_graph(nodes, edges)
        assert not result.is_valid
        codes = [e.code for e in result.errors]
        assert "PIPE_007" in codes

    def test_universal_categories_accept_any_data_type(self):
        """Flow, condition, transform, trigger categories are universal."""
        for cat in [NodeCategory.FLOW, NodeCategory.FLOW, NodeCategory.DATA_TRANSFORMATION]:
            nodes = [_node("a", category=cat), _node("b", category=cat)]
            edges = [_edge("a", "b", data_type="exotic")]
            result = validate_graph(nodes, edges)
            assert result.is_valid, f"Category {cat} should be universal"


# ---------------------------------------------------------------------------
# Max nodes / edges enforcement (PIPE_005)
# ---------------------------------------------------------------------------


class TestMaxNodesEdges:
    def test_101_nodes_rejected(self):
        nodes = [_node(f"n{i}") for i in range(101)]
        result = validate_graph(nodes, [])
        assert not result.is_valid
        codes = [e.code for e in result.errors]
        assert "PIPE_005" in codes

    def test_100_nodes_accepted(self):
        nodes = [_node(f"n{i}") for i in range(100)]
        result = validate_graph(nodes, [])
        assert result.is_valid

    def test_201_edges_rejected(self):
        nodes = [_node("a"), _node("b")]
        edges = [_edge("a", "b", edge_id=f"e{i}") for i in range(201)]
        result = validate_graph(nodes, edges)
        assert not result.is_valid
        codes = [e.code for e in result.errors]
        assert "PIPE_005" in codes

    def test_200_edges_accepted(self):
        nodes = [_node("a"), _node("b")]
        edges = [_edge("a", "b", edge_id=f"e{i}") for i in range(200)]
        result = validate_graph(nodes, edges)
        assert result.is_valid


# ---------------------------------------------------------------------------
# Trigger incoming edge rejection (PIPE_001)
# ---------------------------------------------------------------------------


class TestTriggerIncomingEdge:
    def test_trigger_with_incoming_edge_rejected(self):
        trigger = _node("t", category=NodeCategory.TRIGGER, alias="my_trigger")
        action = _node("a")
        edges = [_edge("a", "t")]
        result = validate_graph([trigger, action], edges)
        assert not result.is_valid
        codes = [e.code for e in result.errors]
        assert "PIPE_001" in codes

    def test_trigger_with_outgoing_edge_accepted(self):
        trigger = _node("t", category=NodeCategory.TRIGGER)
        action = _node("a")
        edges = [_edge("t", "a")]
        result = validate_graph([trigger, action], edges)
        assert result.is_valid


# ---------------------------------------------------------------------------
# Alias format (PIPE_023)
# ---------------------------------------------------------------------------


class TestAliasFormat:
    """Both middlewares match ``{{nodes.<alias>.output.*}}`` with ``[a-zA-Z0-9_]+``,
    so an alias with a hyphen, a space or a dot could never be referenced — the
    reference would reach the handler as a literal string. The canvas already
    generates only ``[a-z0-9_]{1,32}``; this stops a hand-edited alias."""

    import pytest as _pytest

    @_pytest.mark.parametrize("alias", ["transcribe", "n_1", "a", "x" * 32, "proxy_2"])
    def test_valid_aliases_accepted(self, alias):
        assert validate_graph([_node("n1", alias=alias)], []).is_valid

    @_pytest.mark.parametrize(
        "alias", ["my-node", "Default Handler", "Proxy", "a.b", "x" * 33, "naïve"]
    )
    def test_invalid_aliases_rejected(self, alias):
        result = validate_graph([_node("n1", alias=alias)], [])
        errors = [e for e in result.errors if e.code == "PIPE_023"]
        assert len(errors) == 1
        assert errors[0].instance_id == "n1"
        assert f"'{alias}'" in errors[0].message


# ---------------------------------------------------------------------------
# Alias uniqueness (PIPE_017)
# ---------------------------------------------------------------------------


class TestAliasUniqueness:
    """An alias is what `{{nodes.<alias>.output.*}}` resolves THROUGH, and two
    alias-keyed symbol tables assume it identifies exactly one node:
    `infra/sfn_generator.py`'s `_full_alias_map` (last writer wins) and the ARN
    table `domain/incremental.py` feeds to the ASL hash.

    Nothing validated it, so a duplicate made both depend on node ORDER: a
    pipeline could deploy and then read the wrong node's output, silently. It
    surfaced as a Hypothesis property asserting that shuffling the node list
    cannot change the computed diff — which genuinely fails when an alias is
    shared.
    """

    def test_duplicate_alias_rejected(self):
        nodes = [_node("n1", alias="transcribe"), _node("n2", alias="transcribe")]
        result = validate_graph(nodes, [])
        assert not result.is_valid
        assert "PIPE_017" in [e.code for e in result.errors]

    def test_the_message_names_the_alias_and_every_node_sharing_it(self):
        nodes = [_node("n1", alias="dup"), _node("n2", alias="dup"), _node("n3", alias="dup")]
        result = validate_graph(nodes, [])
        message = next(e.message for e in result.errors if e.code == "PIPE_017")
        assert "'dup'" in message
        assert "3 nodes" in message
        for iid in ("n1", "n2", "n3"):
            assert iid in message

    def test_distinct_aliases_accepted(self):
        nodes = [_node("n1", alias="presign"), _node("n2", alias="transcribe")]
        assert validate_graph(nodes, []).is_valid

    def test_a_trigger_sharing_an_action_alias_is_rejected(self):
        # The trigger's alias lives in the SAME map — `_full_alias_map` is built
        # over ALL nodes including triggers — so this collision is the one that
        # breaks `{{nodes.manual_trigger.output.asset_id}}`.
        nodes = [
            _node("t", category=NodeCategory.TRIGGER, alias="shared"),
            _node("a", alias="shared"),
        ]
        result = validate_graph(nodes, [_edge("t", "a")])
        assert not result.is_valid
        assert "PIPE_017" in [e.code for e in result.errors]

    def test_empty_aliases_are_not_a_collision(self):
        # An alias-less node resolves through nothing, so several of them are not
        # ambiguous the way a shared name is. Grouping them would reject valid
        # pipelines authored without aliases.
        nodes = [
            NodeConfig(
                instance_id="n1",
                node_type="test",
                alias="",
                category=NodeCategory.MEDIA_PROCESSING,
                execution_pattern=ExecutionPattern.LAMBDA,
            ),
            NodeConfig(
                instance_id="n2",
                node_type="test",
                alias="",
                category=NodeCategory.MEDIA_PROCESSING,
                execution_pattern=ExecutionPattern.LAMBDA,
            ),
        ]
        assert validate_graph(nodes, []).is_valid

    def test_reported_once_per_alias_not_once_per_node(self):
        nodes = [_node("n1", alias="dup"), _node("n2", alias="dup"), _node("n3", alias="dup")]
        result = validate_graph(nodes, [])
        assert len([e for e in result.errors if e.code == "PIPE_017"]) == 1

    def test_the_finding_is_order_independent(self):
        # The bug it guards is an order dependency, so the guard itself must not
        # have one.
        forward = [_node("n1", alias="dup"), _node("n2", alias="dup")]
        reverse = [_node("n2", alias="dup"), _node("n1", alias="dup")]
        forward_msg = next(e.message for e in validate_graph(forward, []).errors)
        reverse_msg = next(e.message for e in validate_graph(reverse, []).errors)
        assert forward_msg == reverse_msg


# ---------------------------------------------------------------------------
# Combined validation
# ---------------------------------------------------------------------------


class TestValidatePipelineConfiguration:
    def test_valid_pipeline(self):
        trigger = _node("t", category=NodeCategory.TRIGGER)
        action = _node("a")
        result = validate_pipeline_configuration(
            nodes=[trigger, action],
            edges=[_edge("t", "a")],
            name="my-pipeline",
        )
        assert result.is_valid

    def test_invalid_name_and_cycle(self):
        """Both name and graph errors are collected."""
        nodes = [_node("a"), _node("b")]
        edges = [_edge("a", "b"), _edge("b", "a")]
        result = validate_pipeline_configuration(
            nodes=nodes,
            edges=edges,
            name="",
        )
        assert not result.is_valid
        codes = {e.code for e in result.errors}
        assert "PIPE_004" in codes
        assert "PIPE_006" in codes

    def test_multiple_errors_collected(self):
        """Trigger incoming + cycle errors are both reported."""
        trigger = _node("t", category=NodeCategory.TRIGGER, alias="trigger")
        action = _node("a", alias="action")
        edges = [_edge("a", "t"), _edge("t", "a")]
        result = validate_pipeline_configuration(
            nodes=[trigger, action],
            edges=edges,
            name="valid-name",
        )
        assert not result.is_valid
        codes = {e.code for e in result.errors}
        assert "PIPE_001" in codes


# ---------------------------------------------------------------------------
# Event pattern validation (PIPE_008)
# ---------------------------------------------------------------------------


from domain.validation import validate_event_pattern


class TestValidateEventPattern:
    def test_valid_simple_pattern(self):
        pattern = {"source": ["media-lake.assets"], "detail-type": ["AssetCreated"]}
        result = validate_event_pattern(pattern)
        assert result.is_valid

    def test_valid_detail_pattern(self):
        pattern = {
            "source": ["media-lake.assets"],
            "detail": {"asset_type": ["video", "image"]},
        }
        result = validate_event_pattern(pattern)
        assert result.is_valid

    def test_valid_content_filter(self):
        pattern = {
            "source": [{"prefix": "media-lake"}],
        }
        result = validate_event_pattern(pattern)
        assert result.is_valid

    def test_valid_numeric_filter(self):
        pattern = {
            "detail": {"size": [{"numeric": [">", 0, "<=", 1000]}]},
        }
        result = validate_event_pattern(pattern)
        assert result.is_valid

    def test_empty_pattern_rejected(self):
        result = validate_event_pattern({})
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_008"

    def test_non_dict_rejected(self):
        result = validate_event_pattern("not a dict")  # type: ignore[arg-type]
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_008"

    def test_invalid_top_level_field(self):
        pattern = {"invalid_field": ["value"]}
        result = validate_event_pattern(pattern)
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_008"
        assert "invalid_field" in result.errors[0].message

    def test_non_array_top_level_value(self):
        pattern = {"source": "should-be-array"}
        result = validate_event_pattern(pattern)
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_008"

    def test_detail_must_be_object(self):
        pattern = {"detail": ["should-be-object"]}
        result = validate_event_pattern(pattern)
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_008"

    def test_invalid_content_operator(self):
        pattern = {"source": [{"bad-operator": "value"}]}
        result = validate_event_pattern(pattern)
        assert not result.is_valid
        assert "bad-operator" in result.errors[0].message

    def test_nested_detail_validation(self):
        pattern = {
            "detail": {
                "metadata": {
                    "tags": ["video"],
                },
            },
        }
        result = validate_event_pattern(pattern)
        assert result.is_valid

    def test_boolean_and_null_values_are_exact_matches(self):
        # EventBridge matches JSON booleans and null exactly, e.g. a connector's
        # decodable_from_start flag: {"detail": {"decodable_from_start": [true]}}.
        assert validate_event_pattern({"detail": {"flag": [True, None]}}).is_valid

    def test_invalid_value_type_in_array(self):
        pattern = {"source": [["nested"]]}  # a list is not a value or a filter
        result = validate_event_pattern(pattern)
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_008"

    def test_multiple_valid_fields(self):
        pattern = {
            "source": ["media-lake.assets"],
            "detail-type": ["AssetCreated", "AssetUpdated"],
            "account": ["123456789012"],
            "region": ["us-east-1"],
        }
        result = validate_event_pattern(pattern)
        assert result.is_valid

    def test_detail_non_array_non_object_value(self):
        pattern = {"detail": {"key": "string-not-allowed"}}
        result = validate_event_pattern(pattern)
        assert not result.is_valid
        assert result.errors[0].code == "PIPE_008"

    def test_exists_filter(self):
        pattern = {"detail": {"key": [{"exists": True}]}}
        result = validate_event_pattern(pattern)
        assert result.is_valid

    def test_anything_but_filter(self):
        pattern = {"source": [{"anything-but": ["aws.ec2"]}]}
        result = validate_event_pattern(pattern)
        assert result.is_valid


class TestTriggerFormDeclaration:
    """PIPE_034 — a trigger form the Bin could not render is refused at save time."""

    def _pipeline(self, trigger_form):
        trigger = _node("t", category=NodeCategory.TRIGGER, alias="manual_trigger")
        trigger.configuration = {"trigger_form": trigger_form}
        action = _node("a")
        return validate_pipeline_configuration(
            nodes=[trigger, action], edges=[_edge("t", "a")], name="social-reframe"
        )

    def test_a_well_formed_form_is_accepted(self):
        result = self._pipeline(
            [
                {
                    "name": "aspect_ratios",
                    "type": "multiselect",
                    "label": "Aspect ratios",
                    "required": True,
                    "default": ["9x16"],
                    "options": [
                        {"value": "9x16", "label": "9:16"},
                        {"value": "1x1", "label": "1:1"},
                    ],
                },
                {"name": "note", "type": "text", "label": "Note"},
            ]
        )
        assert result.is_valid, [e.message for e in result.errors]

    def test_an_empty_or_absent_form_is_fine(self):
        assert self._pipeline([]).is_valid
        assert self._pipeline(None).is_valid

    def test_malformed_fields_are_refused_by_name(self):
        result = self._pipeline(
            [
                {"name": "q", "type": "select", "label": "Q"},  # no options
                {"name": "n", "type": "colour", "label": "N"},  # unknown type
                {"type": "text", "label": "no name"},
            ]
        )
        assert not result.is_valid
        pipe_034 = [e for e in result.errors if e.code == "PIPE_034"]
        assert len(pipe_034) == 3
        assert all(e.message.startswith("'manual_trigger': ") for e in pipe_034)
        assert all(e.instance_id == "t" for e in pipe_034)
