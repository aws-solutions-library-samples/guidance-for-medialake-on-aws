"""Conformance tests for contracts/entity-context-summary.

Producer = the entities domain's context-summary route; consumers = the
frontend page renderer (jump bar / header / breadcrumb) and the section read
routes' cross-checks. Mirrors the metadata-diff harness (per-family module,
NOT the events library): the schema is a well-formed draft 2020-12 document,
the golden fixture conforms, the payload shape is CLOSED, and the two rung
vocabularies (view echo + fallback nulls) hold.
"""

from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator

CONTRACTS_DIR = Path(__file__).resolve().parent.parent
SUMMARY_DIR = CONTRACTS_DIR / "entity-context-summary"
SCHEMA_PATH = SUMMARY_DIR / "context-summary.schema.json"
FIXTURE_PATH = SUMMARY_DIR / "fixtures" / "context-summary.valid.json"


def _load(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _valid_payload() -> dict:
    return _load(FIXTURE_PATH)


def test_context_summary_schema_is_valid_draft2020():
    schema = _load(SCHEMA_PATH)
    Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert "$id" in schema


def test_context_summary_fixture_conforms():
    schema = _load(SCHEMA_PATH)
    fixture = _load(FIXTURE_PATH)
    Draft202012Validator(schema).validate(fixture)


def test_closed_shape_rejects_unknown_top_level_field():
    """READ-payload rule 1: the renderer never receives fields it ignores."""
    validator = Draft202012Validator(_load(SCHEMA_PATH))
    payload = _valid_payload()
    payload["extraBlock"] = {"anything": True}
    errors = list(validator.iter_errors(payload))
    assert errors, "expected an additionalProperties violation at the top level"


def test_actions_values_must_be_booleans_but_keys_are_open():
    """The ONE deliberate opening: action names evolve, value shape is pinned."""
    validator = Draft202012Validator(_load(SCHEMA_PATH))

    evolved = _valid_payload()
    evolved["actions"]["runWorkflow"] = True  # a future affordance — legal
    assert not list(validator.iter_errors(evolved))

    broken = _valid_payload()
    broken["actions"]["update"] = "yes"  # non-boolean value — illegal
    assert list(validator.iter_errors(broken))


def test_fallback_echo_nulls_are_legal():
    """The fallback rung's EXPLICIT null scope/version must validate."""
    validator = Draft202012Validator(_load(SCHEMA_PATH))
    payload = _valid_payload()
    payload["view"] = {
        "entityType": "location",
        "scope": None,
        "version": None,
        "rung": "fallback",
    }
    assert not list(validator.iter_errors(payload))


def test_direction_outside_enum_rejected():
    validator = Draft202012Validator(_load(SCHEMA_PATH))
    payload = _valid_payload()
    payload["counts"]["relationships"][0]["direction"] = "sideways"
    assert list(validator.iter_errors(payload))


def test_ancestry_chain_capped_at_five():
    validator = Draft202012Validator(_load(SCHEMA_PATH))
    payload = _valid_payload()
    element = {
        "entityId": "ent-x",
        "title": "X",
        "entityTypeId": "location",
        "tombstone": False,
    }
    payload["ancestry"][0]["chain"] = [dict(element, entityId=f"ent-{i}") for i in range(6)]
    assert list(validator.iter_errors(payload)), "expected a maxItems violation at 6 elements"


def test_requires_core_fields():
    validator = Draft202012Validator(_load(SCHEMA_PATH))
    errors = list(validator.iter_errors({"entityId": "ent-1"}))
    assert errors, "expected missing-required errors"


# ---------------------------------------------------------------------------
# actionSlots — the per-slot effective action set
# ---------------------------------------------------------------------------


def _header_slot(**overrides) -> dict:
    slot = {
        "slotId": "header:0",
        "placement": "header",
        "actionType": "workflow-trigger",
        "workflowId": "pipe-1",
    }
    slot.update(overrides)
    return slot


def test_action_slots_is_required():
    """A payload that omits the block is INVALID, not permissively empty.

    Required rather than optional so a deployment cannot quietly stop evaluating the set:
    an absent key and an empty array are read the same way by a fail-closed renderer, which
    is exactly why only the schema can tell them apart.
    """
    validator = Draft202012Validator(_load(SCHEMA_PATH))
    payload = _valid_payload()
    del payload["actionSlots"]
    assert list(validator.iter_errors(payload)), "expected a missing-required error"


def test_empty_action_slots_is_legal():
    """ "Evaluated, nothing offered" is the common case and must validate."""
    validator = Draft202012Validator(_load(SCHEMA_PATH))
    payload = _valid_payload()
    payload["actionSlots"] = []
    assert not list(validator.iter_errors(payload))


def test_action_slot_shape_is_closed():
    validator = Draft202012Validator(_load(SCHEMA_PATH))
    payload = _valid_payload()
    payload["actionSlots"] = [_header_slot(confirmation={"prompt": "sure?"})]
    assert list(validator.iter_errors(payload)), (
        "RESERVED authoring fields must never reach the renderer"
    )


def test_reserved_placement_can_never_appear():
    """`relationship-contextual` is RESERVED in the definition contract, so it is
    never evaluated and must not be expressible in the evaluated set."""
    validator = Draft202012Validator(_load(SCHEMA_PATH))
    payload = _valid_payload()
    payload["actionSlots"] = [_header_slot(placement="relationship-contextual")]
    assert list(validator.iter_errors(payload))


def test_header_slot_may_not_name_a_section():
    validator = Draft202012Validator(_load(SCHEMA_PATH))
    payload = _valid_payload()
    payload["actionSlots"] = [_header_slot(sectionId="linked-assets")]
    assert list(validator.iter_errors(payload))


def test_section_bearing_placements_must_name_a_section():
    validator = Draft202012Validator(_load(SCHEMA_PATH))
    schema = _load(SCHEMA_PATH)
    for placement in ("section", "row", "selection"):
        payload = _valid_payload()
        payload["actionSlots"] = [_header_slot(slotId=f"{placement}:0", placement=placement)]
        assert list(validator.iter_errors(payload)), f"{placement} without sectionId must fail"

        payload["actionSlots"][0]["sectionId"] = "linked-assets"
        assert not list(Draft202012Validator(schema).iter_errors(payload)), (
            f"{placement} with sectionId must pass"
        )


def test_action_slot_label_is_optional_but_workflow_id_is_not():
    validator = Draft202012Validator(_load(SCHEMA_PATH))
    payload = _valid_payload()
    payload["actionSlots"] = [_header_slot()]
    assert not list(validator.iter_errors(payload)), "label is optional"

    payload["actionSlots"] = [{k: v for k, v in _header_slot().items() if k != "workflowId"}]
    assert list(validator.iter_errors(payload)), "workflowId is required"
