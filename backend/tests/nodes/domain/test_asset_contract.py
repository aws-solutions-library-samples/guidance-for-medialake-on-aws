"""Tests for the consumes/produces manifest contract."""

import pytest
from domain.asset_contract import (
    ComponentsMode,
    NodeConsumes,
    NodeProduces,
    ProduceTarget,
    SubjectRequirement,
)
from pydantic import ValidationError

# ---------------------------------------------------------------------------
# consumes
# ---------------------------------------------------------------------------


def test_the_default_leaves_a_node_asset_agnostic():
    consumes = NodeConsumes()
    assert consumes.subject is SubjectRequirement.NONE
    assert consumes.accepts == []
    assert consumes.components is ComponentsMode.PRIMARY


def test_a_declared_subject_carries_its_ordered_accepts():
    consumes = NodeConsumes.model_validate(
        {"subject": "required", "accepts": ["proxy/viewing", "source/original"]}
    )
    assert consumes.subject is SubjectRequirement.REQUIRED
    # Order is the declaration: it is the node's preference, walked in one request.
    assert consumes.accepts == ["proxy/viewing", "source/original"]


def test_a_bare_type_is_accepted_as_a_wildcard():
    assert NodeConsumes.model_validate({"subject": "required", "accepts": ["proxy"]}).accepts == [
        "proxy"
    ]


def test_components_all_is_declarable_for_a_package_processor():
    consumes = NodeConsumes.model_validate(
        {"subject": "required", "accepts": ["master/mezzanine"], "components": "all"}
    )
    assert consumes.components is ComponentsMode.ALL


def test_a_needed_subject_without_accepts_is_refused():
    # "needs an asset" with no purposes is unactionable: the middleware has nothing to
    # resolve against and a deploy check has nothing to verify.
    with pytest.raises(ValidationError, match="accepts is"):
        NodeConsumes.model_validate({"subject": "required"})


def test_accepts_without_a_subject_is_refused():
    # The other direction of the same inconsistency — declaring purposes for an asset
    # the node says it does not use.
    with pytest.raises(ValidationError, match="subject is 'none'"):
        NodeConsumes.model_validate({"accepts": ["proxy/viewing"]})


def test_a_repeated_purpose_is_refused():
    with pytest.raises(ValidationError, match="must not repeat"):
        NodeConsumes.model_validate(
            {"subject": "required", "accepts": ["proxy/viewing", "proxy/viewing"]}
        )


@pytest.mark.parametrize("bad", ["viewing_proxy", "Proxy/Viewing", "proxy/", "/viewing"])
def test_a_malformed_purpose_spelling_is_refused(bad):
    with pytest.raises(ValidationError, match="type/subtype"):
        NodeConsumes.model_validate({"subject": "required", "accepts": [bad]})


def test_an_unknown_subject_requirement_is_refused():
    with pytest.raises(ValidationError):
        NodeConsumes.model_validate({"subject": "maybe", "accepts": ["proxy/viewing"]})


# ---------------------------------------------------------------------------
# produces
# ---------------------------------------------------------------------------


def _produces(**overrides):
    body = {
        "target": "new_representation",
        "representation": {"purposes": ["proxy/viewing"], "structure": "single_file"},
        "components": [{"role": "primary", "kind": "video"}],
    }
    body.update(overrides)
    return NodeProduces.model_validate(body)


def test_a_new_representation_declaration_round_trips():
    produces = _produces()
    assert produces.target is ProduceTarget.NEW_REPRESENTATION
    assert produces.representation.purposes == ["proxy/viewing"]
    assert produces.components[0].role == "primary"


def test_a_component_added_to_an_existing_representation_needs_no_representation():
    produces = NodeProduces.model_validate(
        {
            "target": "existing_representation",
            "components": [{"role": "audio.dialogue", "kind": "audio"}],
        }
    )
    assert produces.target is ProduceTarget.EXISTING_REPRESENTATION
    assert produces.representation is None


def test_a_new_representation_without_its_declaration_is_refused():
    with pytest.raises(ValidationError, match="representation"):
        NodeProduces.model_validate(
            {"target": "new_representation", "components": [{"role": "primary"}]}
        )


def test_producing_no_components_is_refused():
    # A representation with no essence is unreachable bytes, not a valid state.
    with pytest.raises(ValidationError, match="no components"):
        _produces(components=[])


def test_two_components_claiming_one_role_are_refused():
    # A component id derives from (representation_id, role), so two components in one
    # slot would derive the same id and the second would silently overwrite the first.
    with pytest.raises(ValidationError, match="same role twice"):
        _produces(
            components=[
                {"role": "audio.dialogue", "kind": "audio"},
                {"role": "audio.dialogue", "kind": "audio"},
            ]
        )


def test_two_discriminators_of_one_slot_are_distinct_and_allowed():
    produces = _produces(
        components=[
            {"role": "audio.dialogue", "kind": "audio"},
            {"role": "audio.music", "kind": "audio"},
        ]
    )
    assert [c.role for c in produces.components] == ["audio.dialogue", "audio.music"]


def test_a_wildcard_purpose_cannot_be_produced():
    # A bare type is a read-side wildcard. Writing "some kind of proxy" is not a thing
    # a producer can mean, and storing it would make the representation unresolvable
    # by any exact request.
    with pytest.raises(ValidationError, match="exact 'type/subtype'"):
        _produces(representation={"purposes": ["proxy"], "structure": "single_file"})


def test_producing_no_purposes_is_refused():
    with pytest.raises(ValidationError):
        _produces(representation={"purposes": [], "structure": "single_file"})


@pytest.mark.parametrize("bad", ["Primary", "audio.dialogue.alt", "audio.", ".dialogue"])
def test_a_malformed_role_is_refused(bad):
    with pytest.raises(ValidationError, match="slot"):
        _produces(components=[{"role": bad}])
