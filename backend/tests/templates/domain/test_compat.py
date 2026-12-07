"""Unit tests for domain.compat — the per-kind public-contract diff and the semver gate."""

from __future__ import annotations

import copy

import pytest
from domain.compat import (
    assert_semver_honest,
    breaking_changes,
    comparison_base,
    pipeline_contract,
)
from domain.errors import NonMajorBreakingChangeError


def _codes(kind, old, new) -> list[str]:
    return [c.code for c in breaking_changes(kind, old, new)]


# ---------------------------------------------------------------------------
# comparison base
# ---------------------------------------------------------------------------


def test_comparison_base_is_the_highest_lower_version_on_the_same_line() -> None:
    published = ["1.0.0", "1.2.0", "1.3.0", "2.0.0"]
    assert comparison_base("1.2.5", published) == "1.2.0"
    assert comparison_base("1.4.0", published) == "1.3.0"


def test_first_release_of_a_major_has_no_base() -> None:
    assert comparison_base("2.0.0", ["1.0.0", "1.9.0"]) is None
    assert comparison_base("1.0.0", []) is None


def test_zero_major_lines_are_minors() -> None:
    # ^0.2.0 means <0.3.0, so 0.3.0 starts a new line.
    assert comparison_base("0.3.0", ["0.2.0"]) is None
    assert comparison_base("0.2.1", ["0.2.0"]) == "0.2.0"


# ---------------------------------------------------------------------------
# schema
# ---------------------------------------------------------------------------

SCHEMA = {
    "namespace": "entity.interview",
    "scope": "entity",
    "plane": "asset",
    "fields": [{"fieldId": "f1", "name": "title"}, {"fieldId": "f2", "name": "date"}],
    "keyPolicy": {"mode": "natural"},
    "relationship": {"sourceTypes": ["asset"], "targetTypes": ["topic"], "cardinality": "many"},
}


def test_schema_additive_change_is_compatible() -> None:
    new = copy.deepcopy(SCHEMA)
    new["fields"].append({"fieldId": "f3", "name": "venue"})
    new["relationship"]["targetTypes"].append("person")
    new["description"] = "edited"
    assert _codes("schema", SCHEMA, new) == []


def test_schema_breaking_changes() -> None:
    new = copy.deepcopy(SCHEMA)
    new["namespace"] = "entity.talk"
    new["fields"] = [{"fieldId": "f1", "name": "headline"}]
    new["keyPolicy"] = {"mode": "minted"}
    new["relationship"]["sourceTypes"] = []
    assert _codes("schema", SCHEMA, new) == [
        "schema.fields.removed:f2",
        "schema.fields.renamed:f1",
        "schema.keyPolicy.changed",
        "schema.namespace.changed",
        "schema.relationship.sourceTypes.removed:asset",
    ]


# ---------------------------------------------------------------------------
# prompt
# ---------------------------------------------------------------------------

PROMPT = {
    "draft": {
        "category": "chat",
        "modalityIo": {"input": ["text"], "output": ["json"]},
        "slots": [
            {"name": "transcript", "type": "string", "required": True},
            {"name": "hint", "type": "string", "required": False},
        ],
        "outputContract": {
            "jsonSchema": {
                "type": "object",
                "required": ["segments"],
                "properties": {
                    "segments": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"kind": {"type": "string", "enum": ["a", "b"]}},
                        },
                    },
                    "notes": {"type": "string"},
                },
            }
        },
    }
}


def test_prompt_compatible_changes() -> None:
    new = copy.deepcopy(PROMPT)
    d = new["draft"]
    d["slots"].append({"name": "locale", "type": "string", "required": False})
    d["slots"][1]["required"] = False
    d["outputContract"]["jsonSchema"]["properties"]["extra"] = {"type": "string"}
    d["outputContract"]["jsonSchema"]["required"].append("notes")
    d["modalityIo"]["input"] = []  # accepts less input: callers are unaffected
    assert _codes("prompt", PROMPT, new) == []


def test_prompt_breaking_changes() -> None:
    new = copy.deepcopy(PROMPT)
    d = new["draft"]
    d["slots"] = [
        {"name": "transcript", "type": "array", "required": True},
        {"name": "speakers", "type": "string", "required": True},
    ]
    schema = d["outputContract"]["jsonSchema"]
    del schema["properties"]["notes"]
    schema["required"] = []
    schema["properties"]["segments"]["items"]["properties"]["kind"]["enum"] = ["a", "b", "c"]
    assert _codes("prompt", PROMPT, new) == [
        "prompt.output.enum_widened:$.segments[].kind",
        "prompt.output.optional:$.segments",
        "prompt.output.removed:$.notes",
        "prompt.slots.removed:hint",
        "prompt.slots.required_added:speakers",
        "prompt.slots.retyped:transcript",
    ]


def test_prompt_moving_output_to_a_schema_ref_is_not_judged_here() -> None:
    new = copy.deepcopy(PROMPT)
    new["draft"]["outputContract"] = {"schemaRef": "{{ref:schema.review}}"}
    assert _codes("prompt", PROMPT, new) == []


def test_prompt_new_input_modality_breaks_callers() -> None:
    new = copy.deepcopy(PROMPT)
    new["draft"]["modalityIo"]["input"] = ["text", "image"]
    assert _codes("prompt", PROMPT, new) == ["prompt.modality.input_added:image"]


# ---------------------------------------------------------------------------
# pipeline — the four-surface contract
# ---------------------------------------------------------------------------


def _pipeline(*nodes, edges=()) -> dict:
    return {"nodes": list(nodes), "edges": list(edges)}


def _node(node_id: str, node_type: str, category: str = "x", **cfg) -> dict:
    return {
        "instanceId": node_id,
        "nodeType": node_type,
        "category": category,
        "configuration": cfg,
    }


def _trigger(node_type: str, **cfg) -> dict:
    return _node("t", node_type, "trigger", **cfg)


DIARIZE = _pipeline(
    _trigger("connector-ingest-trigger", asset_types=["audio", "video"], connectors=[]),
    _node(
        "w",
        "update-asset-metadata",
        namespace="speech.diarization",
        segmentsNamespace="audio.speaker-turns",
    ),
    _node("r", "representation-register", outputPurposes=["analysis/speech"]),
    _node(
        "m",
        "materialize-entity-graph",
        root={"entityTypeId": "interview"},
        edges=[{"relationshipType": "has-participant"}],
    ),
    _node("x", "transcribe-audio", model="v1", label="internal"),
)


def test_pipeline_contract_is_derived_from_the_body() -> None:
    contract = pipeline_contract(DIARIZE)
    assert set(contract.activation) == {"connector-ingest-trigger"}
    assert contract.products == {
        "metadata:speech.diarization",
        "segments:audio.speaker-turns",
        "representation:analysis/speech",
        "entity:interview",
        "relationship:has-participant",
    }
    assert not contract.invokable


def test_pipeline_internals_and_widening_are_compatible() -> None:
    new = copy.deepcopy(DIARIZE)
    new["nodes"][0]["configuration"]["asset_types"].append("image")
    new["nodes"][4]["configuration"]["model"] = "v2"  # implementation
    new["nodes"].append(_node("y", "update-asset-metadata", namespace="speech.extra"))
    assert _codes("pipeline", DIARIZE, new) == []


def test_pipeline_renamed_product_breaks_consumers() -> None:
    # The native-diarization 1.3.0 -> 1.4.0 shape: `diarization` became `speech.diarization`,
    # and every consumer triggering on the old namespace stopped running.
    old = _pipeline(_node("w", "update-asset-metadata", namespace="diarization"))
    new = _pipeline(_node("w", "update-asset-metadata", namespace="speech.diarization"))
    assert _codes("pipeline", old, new) == ["pipeline.products.removed:metadata:diarization"]


def test_update_asset_metadata_v1_and_v2_spellings_name_the_same_product() -> None:
    v1 = _pipeline(
        _node("w", "update-asset-metadata", updateRepresentation={"purpose": "source/original"})
    )
    v2 = _pipeline(
        _node("w", "update-asset-metadata", grain="representation", purpose="source/original")
    )
    assert _codes("pipeline", v1, v2) == []


def test_runtime_and_installer_values_are_not_products() -> None:
    old = _pipeline(
        _node("w", "update-asset-metadata", namespace="{{nodes.x.output.ns}}"),
        _node("s", "store-embeddings", indexId="${index_id}"),
    )
    assert pipeline_contract(old).products == set()


def test_pipeline_activation_narrowing_breaks() -> None:
    new = copy.deepcopy(DIARIZE)
    new["nodes"][0]["configuration"]["asset_types"] = ["video"]
    new["nodes"][0]["configuration"]["connectors"] = ["c1"]
    assert _codes("pipeline", DIARIZE, new) == [
        "pipeline.activation.connector-ingest-trigger.asset_types.removed:audio",
        "pipeline.activation.connector-ingest-trigger.connectors.narrowed",
    ]


def test_pipeline_trigger_replaced_breaks() -> None:
    new = copy.deepcopy(DIARIZE)
    new["nodes"][0] = _trigger("manual-trigger")
    assert "pipeline.activation.removed:connector-ingest-trigger" in _codes(
        "pipeline", DIARIZE, new
    )


def test_asset_conditions_added_breaks_removed_does_not() -> None:
    one = [{"id": "diar", "kind": "metadata", "namespace": "speech.diarization"}]
    two = [*one, {"id": "proxy", "kind": "representation", "purposes": ["proxy/viewing"]}]
    a = _pipeline(_trigger("asset-conditions-trigger", conditions=one))
    b = _pipeline(_trigger("asset-conditions-trigger", conditions=two))
    assert [c.split(":")[0] for c in _codes("pipeline", a, b)] == [
        "pipeline.activation.asset-conditions-trigger.condition_added"
    ]
    assert _codes("pipeline", b, a) == []


def test_service_event_filter_added_breaks() -> None:
    a = _pipeline(_trigger("service-event-trigger", service="entities", event_types=["Created"]))
    b = _pipeline(
        _trigger(
            "service-event-trigger",
            service="entities",
            event_types=["Created"],
            detail_filter={"entity_type": ["person"]},
        )
    )
    assert _codes("pipeline", a, b) == [
        "pipeline.activation.service-event-trigger.filter_added:entity_type"
    ]


def test_invocation_inputs_follow_the_input_rules() -> None:
    form = [{"name": "instructions", "type": "text", "required": False}]
    a = _pipeline(_trigger("manual-trigger", trigger_form=form))
    b = _pipeline(
        _trigger(
            "manual-trigger",
            trigger_form=[*form, {"name": "locale", "type": "text", "required": True}],
        )
    )
    assert _codes("pipeline", a, b) == ["pipeline.inputs.required_added:locale"]
    c = _pipeline(_trigger("connector-ingest-trigger", asset_types=["video"]))
    assert "pipeline.invocation.removed" in _codes("pipeline", a, c)


# ---------------------------------------------------------------------------
# agent / entity-view / skill / node
# ---------------------------------------------------------------------------


def test_agent_rules() -> None:
    old = {
        "model_id": "anthropic.claude-x",
        "skill_assignments": [{"skill_id": "s1"}],
        "direct_tool_ids": ["t1"],
    }
    assert _codes("agent", old, {**old, "instructions": "new"}) == []
    assert _codes("agent", old, {**old, "model_id": "anthropic.claude-y"}) == []
    assert _codes(
        "agent", old, {"model_id": "amazon.nova", "skill_assignments": [], "direct_tool_ids": []}
    ) == [
        "agent.model_provider.changed",
        "agent.skills.removed:s1",
        "agent.tools.removed:t1",
    ]
    # An installer-supplied model is not part of the release.
    assert _codes("agent", {"model_id": "${model_id}"}, {"model_id": "amazon.nova"}) == []


def test_entity_view_rules() -> None:
    old = {"entityTypeId": "interview", "scope": "platform", "sections": [{"id": "a"}]}
    assert _codes("entity-view", old, {**old, "sections": []}) == []
    assert _codes("entity-view", old, {**old, "entityTypeId": "talk"}) == [
        "entity_view.entityTypeId.changed"
    ]


def test_skill_rules() -> None:
    old = {"name": "Triage", "toolBindings": ["search"], "requiredScopes": ["assets:read"]}
    assert _codes("skill", old, {**old, "toolBindings": ["search", "open"]}) == []
    assert _codes("skill", old, {**old, "requiredScopes": ["assets:read", "assets:write"]}) == [
        "skill.scopes.added:assets:write"
    ]


def test_node_rules() -> None:
    old = {
        "parameters": [{"name": "a", "type": "text"}],
        "connections": {"outputs": [{"name": "result"}]},
    }
    assert _codes("node", old, {"parameters": [], "connections": {"outputs": []}}) == [
        "node.outputs.removed:result",
        "node.parameters.removed:a",
    ]


def test_unknown_kind_is_refused() -> None:
    with pytest.raises(ValueError, match="no compatibility checker"):
        breaking_changes("dashboard", {}, {})


# ---------------------------------------------------------------------------
# the gate
# ---------------------------------------------------------------------------


def _gate(**kw):
    defaults = {
        "kind": "schema",
        "ref": "resource 'interview'",
        "version": "1.1.0",
        "base_version": "1.0.0",
        "old_body": SCHEMA,
        "new_body": {**SCHEMA, "fields": []},
    }
    return assert_semver_honest(**{**defaults, **kw})


def test_gate_refuses_a_breaking_minor_with_template_035() -> None:
    with pytest.raises(NonMajorBreakingChangeError) as exc:
        _gate()
    assert exc.value.error_code == "TEMPLATE-035"
    assert {c["code"] for c in exc.value.changes} == {
        "schema.fields.removed:f1",
        "schema.fields.removed:f2",
    }


def test_gate_passes_a_new_major_and_a_compatible_minor() -> None:
    assert _gate(base_version=None) == []
    assert _gate(new_body=SCHEMA) == []


def test_waivers_cover_exactly_the_named_changes() -> None:
    with pytest.raises(NonMajorBreakingChangeError):
        _gate(waivers=["schema.fields.removed:f1"])
    waived = _gate(waivers=["schema.fields.removed:f1", "schema.fields.removed:f2"])
    assert [c.code for c in waived] == ["schema.fields.removed:f1", "schema.fields.removed:f2"]


def test_a_declared_breaking_release_must_be_a_new_major() -> None:
    with pytest.raises(NonMajorBreakingChangeError, match="breaking: true"):
        _gate(new_body=SCHEMA, declared_breaking=True)
    assert _gate(base_version=None, declared_breaking=True) == []
