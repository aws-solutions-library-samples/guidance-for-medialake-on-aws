"""The closed unit set and the translated display names on a catalog field.

``unit`` is one of ten values and sits only on a number or integer field (``SCHEMA-084``).
``displayNames`` maps a locale to text, is mutable like ``displayName``, and reaches the version
snapshot, so a screen reads its own language from the one record.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from domain.field_types import FieldUnit

from .test_fields_routes import (
    _OPAQUE,
    _event,
    _field,
    _no_platform_authority,
    _resolve,
    context,
)

__all__ = ["context"]


def _create(**body):
    payload = {"type": "number", "displayName": "Size", **body}
    with (
        patch("api.routes.fields._repository.put_field", side_effect=lambda t, f, **k: f),
        _no_platform_authority(),
    ):
        return _resolve(_event("POST", "/schemas/fields", payload))


@pytest.mark.parametrize("unit", [u.value for u in FieldUnit])
def test_every_unit_in_the_set_is_accepted_on_a_number_field(context, unit):
    status, body = _create(unit=unit)
    assert status == 201, body
    assert body["data"]["unit"] == unit


@pytest.mark.parametrize("field_type", ["number", "integer"])
def test_a_unit_is_accepted_on_an_integer_too(context, field_type):
    status, body = _create(type=field_type, unit="bytes")
    assert status == 201, body


def test_an_unknown_unit_is_schema_084(context):
    status, body = _create(unit="furlongs")
    assert status == 422, body
    assert body["error"]["code"] == "SCHEMA-084"
    assert "furlongs" in body["error"]["message"]


@pytest.mark.parametrize("field_type", ["string", "text", "enum", "boolean", "array", "date"])
def test_a_unit_on_any_other_type_is_schema_084(context, field_type):
    status, body = _create(type=field_type, unit="bytes")
    assert status == 422, body
    assert body["error"]["code"] == "SCHEMA-084"


def test_no_unit_is_always_fine(context):
    status, body = _create(type="string")
    assert status == 201, body
    assert body["data"]["unit"] is None


def test_a_french_name_round_trips_through_create_and_read(context):
    status, body = _create(displayNames={"fr": "Taille", "pt-BR": "Tamanho"})
    assert status == 201, body
    assert body["data"]["displayNames"] == {"fr": "Taille", "pt-BR": "Tamanho"}


def test_a_field_without_names_reads_an_empty_object(context):
    status, body = _create()
    assert body["data"]["displayNames"] == {}


@pytest.mark.parametrize(
    "names",
    [
        {"FR": "Taille"},
        {"french": "Taille"},
        {"fr": ""},
        {"fr": "x" * 201},
        {f"a{chr(97 + i)}": "x" for i in range(9)},
    ],
)
def test_a_bad_display_names_object_is_a_422(context, names):
    status, body = _create(displayNames=names)
    assert status == 422, body


def test_display_names_are_editable_on_patch_and_the_rest_is_kept(context):
    field = _field()
    with (
        patch("api.routes.fields._repository.get_field", return_value=field),
        patch("api.routes.fields._repository.put_field", side_effect=lambda t, f, **k: f),
        _no_platform_authority(),
    ):
        status, body = _resolve(
            _event("PATCH", f"/schemas/fields/{_OPAQUE}", {"displayNames": {"fr": "Titre"}})
        )
    assert status == 200, body
    assert body["data"]["displayNames"] == {"fr": "Titre"}
    assert body["data"]["displayName"] == "Title"


def test_unit_is_still_frozen_on_patch(context):
    with (
        patch("api.routes.fields._repository.get_field", return_value=_field()),
        _no_platform_authority(),
    ):
        status, body = _resolve(_event("PATCH", f"/schemas/fields/{_OPAQUE}", {"unit": "bytes"}))
    assert status == 422, body


def test_the_snapshot_field_equals_the_field_serializer_with_names_and_unit():
    from api.routes.block_versions import _serialize_field
    from api.routes.fields import _serialize

    field = _field(field_type="number").model_copy(
        update={"unit": FieldUnit.MS, "display_names": {"fr": "Durée"}}
    )
    assert _serialize_field(field) == _serialize(field)
    assert _serialize_field(field)["displayNames"] == {"fr": "Durée"}
    assert _serialize_field(field)["unit"] == "ms"
