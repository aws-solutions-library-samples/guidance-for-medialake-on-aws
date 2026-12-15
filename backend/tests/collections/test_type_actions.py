"""The shape and limits of a type's action slots."""

from __future__ import annotations

import copy

import pytest
from domain.errors import CollectionValidationError
from domain.models import MAX_ACTIONS_PER_SLOT
from domain.type_actions import validate_actions

PIPELINE = {
    "id": "export-manifest",
    "label_key": "ACTIONS.EXPORT_MANIFEST",
    "icon": "download",
    "requires": "collections:read",
    "target": {"kind": "pipeline", "pipeline_id": "p-1", "input": "collection"},
}
LINK = {
    "id": "open-board",
    "label": "Open the board",
    "requires": "collections:read",
    "target": {"kind": "link", "route": "/boards/review"},
}


def action(**changes):
    out = copy.deepcopy(PIPELINE)
    out.update(changes)
    return out


def refuses(raw, field_part: str):
    with pytest.raises(CollectionValidationError) as err:
        validate_actions(raw)
    assert err.value.error_code == "INVALID_ACTION"
    assert field_part in (err.value.field or "")
    return err.value


class TestValid:
    def test_nothing_is_no_actions(self):
        assert validate_actions(None).toolbar == []
        assert validate_actions({}).bulk_bar == []

    def test_a_pipeline_and_a_link_in_their_slots(self):
        actions = validate_actions({"toolbar": [PIPELINE], "item_menu": [LINK], "bulk_bar": []})
        assert actions.toolbar[0].target.pipeline_id == "p-1"
        assert actions.toolbar[0].target.input == "collection"
        assert actions.item_menu[0].target.route == "/boards/review"
        assert actions.item_menu[0].label == "Open the board"

    def test_a_pipeline_input_defaults_to_the_collection(self):
        target = {"kind": "pipeline", "pipeline_id": "p"}
        out = validate_actions({"toolbar": [action(target=target)]})
        assert out.toolbar[0].target.input == "collection"

    def test_the_slot_limit_is_inclusive(self):
        many = [action(id=f"a{n}") for n in range(MAX_ACTIONS_PER_SLOT)]
        assert len(validate_actions({"toolbar": many}).toolbar) == MAX_ACTIONS_PER_SLOT


class TestRefused:
    def test_more_than_the_slot_limit(self):
        many = [action(id=f"a{n}") for n in range(MAX_ACTIONS_PER_SLOT + 1)]
        refuses({"toolbar": many}, "actions.toolbar")

    def test_the_limit_is_per_slot(self):
        ten = [action(id=f"a{n}") for n in range(MAX_ACTIONS_PER_SLOT)]
        more = [action(id=f"b{n}") for n in range(MAX_ACTIONS_PER_SLOT)]
        assert validate_actions({"toolbar": ten, "bulk_bar": more}).bulk_bar

    def test_an_unknown_slot_and_a_non_list_slot(self):
        refuses({"sidebar": []}, "actions")
        refuses({"toolbar": {"id": "x"}}, "actions.toolbar")
        refuses(["toolbar"], "actions")

    def test_an_id_used_twice_even_across_slots(self):
        err = refuses({"toolbar": [PIPELINE], "bulk_bar": [action()]}, "actions.bulk_bar[0].id")
        assert "more than once" in err.message

    @pytest.mark.parametrize("bad", ["", "Has Space", "UPPER", "-lead", "x" * 65, 5, None])
    def test_the_id_is_a_slug(self, bad):
        refuses({"toolbar": [action(id=bad)]}, ".id")

    def test_a_label_is_needed(self):
        no_label = action()
        del no_label["label_key"]
        refuses({"toolbar": [no_label]}, "actions.toolbar[0]")

    def test_label_lengths(self):
        refuses({"toolbar": [action(label="x" * 101)]}, ".label")
        refuses({"toolbar": [action(label_key="k" * 201)]}, ".label_key")

    @pytest.mark.parametrize("bad", ["", "read", "Collections:Read", ":read", "a:", 3, None])
    def test_requires_is_a_permission(self, bad):
        refuses({"toolbar": [action(requires=bad)]}, ".requires")

    def test_an_icon_is_a_name(self):
        refuses({"toolbar": [action(icon="Not An Icon")]}, ".icon")

    def test_unknown_keys_are_refused(self):
        refuses({"toolbar": [action(script="x")]}, "actions.toolbar[0]")
        target = {"kind": "pipeline", "pipeline_id": "p", "extra": 1}
        refuses({"toolbar": [action(target=target)]}, ".target")

    def test_a_target_is_needed_with_a_known_kind(self):
        missing = action()
        del missing["target"]
        refuses({"toolbar": [missing]}, ".target")
        refuses({"toolbar": [action(target={"kind": "script"})]}, ".target.kind")
        refuses({"toolbar": [action(target={})]}, ".target.kind")

    def test_a_pipeline_target_needs_its_pipeline_and_no_route(self):
        refuses({"toolbar": [action(target={"kind": "pipeline"})]}, ".target.pipeline_id")
        both = {"kind": "pipeline", "pipeline_id": "p", "route": "/x"}
        refuses({"toolbar": [action(target=both)]}, ".target.route")
        refuses(
            {"toolbar": [action(target={"kind": "pipeline", "pipeline_id": "p", "input": "all"})]},
            ".target.input",
        )

    @pytest.mark.parametrize(
        "route",
        [
            "",
            "boards",
            "//evil.example/x",
            "https://evil.example/x",
            "/has space",
            "/a\nb",
            "/" + "x" * 512,
        ],
    )
    def test_a_link_route_is_an_in_app_path(self, route):
        refuses({"toolbar": [action(target={"kind": "link", "route": route})]}, ".target.route")

    def test_a_link_takes_only_a_route(self):
        mixed = {"kind": "link", "route": "/x", "pipeline_id": "p"}
        refuses({"toolbar": [action(target=mixed)]}, ".target")
