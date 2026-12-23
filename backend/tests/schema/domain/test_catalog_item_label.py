"""A catalog list of objects names the item keys a screen draws (``itemLabel``).

The keys live in the catalog, not in display code. Only a list of objects holds one; the
keys are plain identifiers, at most four, no repeats. The interview participants draw by
name, role and affiliation.
"""

from __future__ import annotations

import pytest
from domain.catalog import CatalogField, field_by_name
from domain.errors import SchemaValidationError
from domain.field_types import MAX_ITEM_LABEL_KEYS, assert_item_label


def _people(**over) -> CatalogField:
    base = {
        "field_id": "fld-00000000-0000-4000-8000-000000000003",
        "name": "people",
        "display_name": "People",
        "field_type": "array",
        "item_type": "object",
        "item_label": ("name", "role"),
    }
    base.update(over)
    return CatalogField(**base)


def test_interview_participants_draw_by_name_role_and_affiliation():
    assert field_by_name("participants").item_label == ("name", "role", "affiliation")


def test_a_list_of_objects_takes_an_item_label():
    assert _people().item_label == ("name", "role")


@pytest.mark.parametrize(
    "over",
    [
        {"field_type": "string", "item_type": None},
        {"item_type": "string"},
        {"item_label": ("name", "name")},
        {"item_label": ("name", "role.title")},
        {"item_label": tuple(f"k{i}" for i in range(MAX_ITEM_LABEL_KEYS + 1))},
    ],
)
def test_the_catalog_refuses_a_bad_item_label(over):
    with pytest.raises(ValueError, match="itemLabel"):
        _people(**over)


def test_an_empty_item_label_is_allowed_on_any_field():
    assert_item_label([], "string", None)


def test_the_route_check_names_item_label():
    with pytest.raises(SchemaValidationError) as caught:
        assert_item_label(["name"], "array", "string", name="fld-x")
    assert "itemLabel" in str(caught.value)
