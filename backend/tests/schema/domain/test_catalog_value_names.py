"""A catalog enum field may carry a display name per value per locale.

The catalog refuses a value the enum lacks, a non-enum field, and a bad locale or text at load;
every closed enum the catalog ships names every value in every language the screens ship.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from domain.catalog import CANONICAL_FIELDS, CatalogField, field_by_name

#: The languages the screens ship: one directory per language under the frontend's locales.
_LOCALES = Path(__file__).resolve().parents[4] / "frontend" / "src" / "i18n" / "locales"
_LANGUAGES = tuple(sorted(p.name for p in _LOCALES.iterdir() if p.is_dir()))

#: Every closed enum the catalog ships. An open enum has no value list to name.
_CLOSED_ENUMS = tuple(
    f.name for f in CANONICAL_FIELDS if f.field_type == "enum" and f.allowed_values
)


def _enum(**over) -> CatalogField:
    base = {
        "field_id": "fld-00000000-0000-4000-8000-000000000002",
        "name": "state",
        "display_name": "State",
        "field_type": "enum",
        "allowed_values": ("draft", "active"),
    }
    return CatalogField(**{**base, **over})


def test_names_for_the_values_of_a_closed_enum_load() -> None:
    field = _enum(value_names={"draft": {"en": "Draft", "fr": "Brouillon"}})
    assert field.value_names["draft"]["fr"] == "Brouillon"


def test_a_field_with_no_names_has_an_empty_map() -> None:
    assert _enum().value_names == {}


def test_a_value_the_enum_lacks_is_refused_at_load() -> None:
    with pytest.raises(ValueError, match="archived"):
        _enum(value_names={"archived": {"en": "Archived"}})


def test_names_on_a_field_that_is_not_an_enum_are_refused_at_load() -> None:
    with pytest.raises(ValueError, match="only an enum"):
        _enum(field_type="string", allowed_values=None, value_names={"a": {"en": "A"}})


@pytest.mark.parametrize("names", [{"FR": "x"}, {"fr": ""}, {"fr": "x" * 201}])
def test_a_bad_locale_or_text_is_refused_at_load(names: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="valueNames"):
        _enum(value_names={"draft": names})


def test_the_shipped_languages_are_english_and_french() -> None:
    assert _LANGUAGES == ("en", "fr")


def test_the_catalog_ships_closed_enums() -> None:
    assert "nameSource" in _CLOSED_ENUMS
    assert "lifecycleState" in _CLOSED_ENUMS


@pytest.mark.parametrize("name", _CLOSED_ENUMS)
def test_each_shipped_enum_names_every_value_in_every_shipped_language(name: str) -> None:
    field = field_by_name(name)
    assert field.allowed_values
    missing = [
        (value, language)
        for value in field.allowed_values
        for language in _LANGUAGES
        if not field.value_names.get(value, {}).get(language)
    ]
    assert not missing, f"{name} has no value name for {missing}"


def test_the_shipped_french_text_is_what_the_screens_read_today() -> None:
    assert field_by_name("verificationState").value_names["human_confirmed"]["fr"] == "Confirmé"
    assert field_by_name("lifecycleState").value_names["archived"]["en"] == "Archived"
    assert field_by_name("identityKind").value_names["human_person"] == {
        "en": "Person",
        "fr": "Personne",
    }
    assert field_by_name("analysisStatus").value_names["live"]["fr"] == "En direct, mise à jour"


#: Open enums whose known values the shipped prompts, schemas and nodes write.
_NAMED_OPEN_ENUMS = (
    "interviewFormat",
    "locationType",
    "nameEvidence",
    "orgType",
    "presence",
    "sentiment",
    "speakerRole",
    "storyType",
    "topicCategory",
)


@pytest.mark.parametrize("name", _NAMED_OPEN_ENUMS)
def test_an_open_enum_names_its_known_values_in_every_shipped_language(name):
    field = field_by_name(name)
    assert field.field_type == "enum" and not field.allowed_values
    assert field.value_names, f"{name} names no known value"
    for value, names in field.value_names.items():
        missing = [lang for lang in _LANGUAGES if not names.get(lang)]
        assert not missing, f"{name}.{value} has no name in {missing}"


def test_every_named_value_of_an_open_enum_has_every_shipped_language():
    for field in CANONICAL_FIELDS:
        if field.field_type != "enum" or field.allowed_values or not field.value_names:
            continue
        for value, names in field.value_names.items():
            assert all(names.get(lang) for lang in _LANGUAGES), (field.name, value)
