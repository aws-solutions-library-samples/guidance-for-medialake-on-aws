"""Translated display names for the values of an enum field (``valueNames``).

``valueNames`` is ``{value: {locale: text}}``. It follows ``displayNames`` (locale rule, length
limits, bounds) and adds one rule: only values the field's closed enum has.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from .test_fields_routes import (
    _OPAQUE,
    _event,
    _field,
    _no_platform_authority,
    _resolve,
    context,
)

__all__ = ["context"]

_ENUM = {"enum": ["unverified", "human_confirmed"]}
_NAMES = {
    "unverified": {"en": "Unverified", "fr": "Non vérifié"},
    "human_confirmed": {"en": "Confirmed", "fr": "Confirmé"},
}


def _create(**body):
    payload = {"type": "enum", "displayName": "State", "constraints": _ENUM, **body}
    with (
        patch("api.routes.fields._repository.put_field", side_effect=lambda t, f, **k: f),
        _no_platform_authority(),
    ):
        return _resolve(_event("POST", "/schemas/fields", payload))


def test_value_names_round_trip_through_create_with_the_values_as_keys(context):
    status, body = _create(valueNames=_NAMES)
    assert status == 201, body
    # The enum values keep their spelling: they are data, never converted to camelCase.
    assert body["data"]["valueNames"] == _NAMES
    assert "humanConfirmed" not in body["data"]["valueNames"]


def test_a_field_without_value_names_reads_an_empty_object(context):
    status, body = _create()
    assert status == 201, body
    assert body["data"]["valueNames"] == {}


def test_a_value_the_enum_does_not_have_is_refused(context):
    status, body = _create(valueNames={"verified": {"en": "Verified"}})
    assert status == 422, body
    assert body["error"]["field"] == "valueNames"
    assert "verified" in body["error"]["message"]


@pytest.mark.parametrize("field_type", ["string", "text", "number", "boolean"])
def test_only_an_enum_field_holds_value_names(context, field_type):
    status, body = _create(type=field_type, constraints={}, valueNames=_NAMES)
    assert status == 422, body
    assert body["error"]["field"] == "valueNames"


def test_an_open_enum_names_the_values_it_is_known_to_hold(context):
    """An open enum has no value list, so any plain value may be named; a value it has no
    name for is shown as stored."""
    status, body = _create(constraints={}, valueNames={"programme_frame": {"fr": "Cadre"}})
    assert status == 201, body


@pytest.mark.parametrize("value", ["", "_lead", "a" * 129, "tab\there", "semi;colon"])
def test_an_open_enum_refuses_a_key_that_is_not_a_plain_value(context, value):
    status, body = _create(constraints={}, valueNames={value: {"fr": "x"}})
    assert status == 422, body
    assert "plain enum value" in body["error"]["message"]


@pytest.mark.parametrize(
    "names",
    [
        {"unverified": {"FR": "x"}},
        {"unverified": {"french": "x"}},
        {"unverified": {"fr": ""}},
        {"unverified": {"fr": "x" * 201}},
        {"unverified": {f"a{chr(97 + i)}": "x" for i in range(9)}},
        {"unverified": "not an object"},
    ],
)
def test_the_locale_rule_and_the_limits_are_those_of_display_names(context, names):
    status, body = _create(valueNames=names)
    # A value that is not an object is refused by the request model (400); the rest by the rule.
    assert status in (400, 422), body


def test_value_names_are_editable_on_patch_against_the_frozen_enum(context):
    field = _field(field_type="enum").model_copy(update={"constraints": _ENUM})
    with (
        patch("api.routes.fields._repository.get_field", return_value=field),
        patch("api.routes.fields._repository.put_field", side_effect=lambda t, f, **k: f),
        _no_platform_authority(),
    ):
        status, body = _resolve(
            _event("PATCH", f"/schemas/fields/{_OPAQUE}", {"valueNames": _NAMES})
        )
        assert status == 200, body
        assert body["data"]["valueNames"] == _NAMES
        status, body = _resolve(
            _event(
                "PATCH",
                f"/schemas/fields/{_OPAQUE}",
                {"valueNames": {"disputed": {"fr": "Contesté"}}},
            )
        )
    assert status == 422, body


def test_a_patch_that_leaves_value_names_out_keeps_them(context):
    field = _field(field_type="enum").model_copy(
        update={"constraints": _ENUM, "value_names": _NAMES}
    )
    with (
        patch("api.routes.fields._repository.get_field", return_value=field),
        patch("api.routes.fields._repository.put_field", side_effect=lambda t, f, **k: f),
        _no_platform_authority(),
    ):
        status, body = _resolve(
            _event("PATCH", f"/schemas/fields/{_OPAQUE}", {"displayNames": {"fr": "État"}})
        )
    assert status == 200, body
    assert body["data"]["valueNames"] == _NAMES


def test_the_snapshot_field_equals_the_field_serializer_with_value_names():
    from api.routes.block_versions import _serialize_field
    from api.routes.fields import _serialize

    field = _field(field_type="enum").model_copy(
        update={"constraints": _ENUM, "value_names": _NAMES}
    )
    assert _serialize_field(field) == _serialize(field)
    assert _serialize_field(field)["valueNames"] == _NAMES


def test_the_resolved_field_and_the_type_summary_carry_the_names():
    from domain.field_summary import summary_of_resolved
    from domain.path_resolver import ResolvedBlockField
    from domain.records import Capability

    resolved = ResolvedBlockField(
        path="state",
        name="state",
        field_id="fld-x",
        block_id="blk-x",
        namespace="entity.x",
        major=1,
        field_type="enum",
        required=False,
        constraints=dict(_ENUM),
        capability=Capability(),
        value_names=_NAMES,
    )
    assert summary_of_resolved(resolved)["value_names"] == _NAMES
