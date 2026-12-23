"""The catalog refuses a unit outside the closed set, a unit on a type that takes none, and a
malformed ``display_names`` map, at load."""

from __future__ import annotations

import pytest
from domain.catalog import CatalogField


def _field(**over) -> CatalogField:
    base = {
        "field_id": "fld-00000000-0000-4000-8000-000000000001",
        "name": "sample",
        "display_name": "Sample",
        "field_type": "number",
    }
    return CatalogField(**{**base, **over})


def test_a_known_unit_on_a_number_loads() -> None:
    assert _field(unit="bytes").unit == "bytes"


def test_an_unknown_unit_is_refused_at_load() -> None:
    with pytest.raises(ValueError, match="furlongs"):
        _field(unit="furlongs")


@pytest.mark.parametrize("field_type", ["string", "text", "enum", "boolean", "date"])
def test_a_unit_on_a_non_number_type_is_refused_at_load(field_type: str) -> None:
    with pytest.raises(ValueError, match="only"):
        _field(field_type=field_type, unit="bytes")


def test_display_names_load_and_default_to_empty() -> None:
    assert _field().display_names == {}
    assert _field(display_names={"fr": "Échantillon"}).display_names == {"fr": "Échantillon"}


@pytest.mark.parametrize("names", [{"french": "x"}, {"fr": ""}, {"fr": "x" * 201}])
def test_a_malformed_display_names_map_is_refused_at_load(names: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="displayNames"):
        _field(display_names=names)
