"""The namespace rule's shared errors and the usable-major reading."""

import pytest
from shared_utilities.namespace_governance import (
    NamespaceNotGoverned,
    NamespaceNoUsableMajor,
    NamespaceWrongScope,
    require_scope,
    require_usable_block,
    usable_major,
)


def test_not_governed_is_a_422_with_its_code_and_field():
    err = NamespaceNotGoverned("acme.shots")
    assert (err.status_code, err.error_code, err.field) == (
        422,
        "METADATA_NAMESPACE_NOT_GOVERNED",
        "acme.shots",
    )


def test_no_usable_major_is_a_422_with_its_code_and_field():
    err = NamespaceNoUsableMajor("acme.shots")
    assert (err.status_code, err.error_code, err.field) == (
        422,
        "METADATA_NAMESPACE_NO_USABLE_MAJOR",
        "acme.shots",
    )


def test_resolvable_major_wins_and_active_major_is_the_fallback():
    assert usable_major({"resolvableMajor": 3, "activeMajor": 2}) == 3
    assert usable_major({"activeMajor": 2}) == 2


@pytest.mark.parametrize(
    "config",
    [
        {"blockId": "b", "activeMajor": None, "resolvableMajor": None},
        {"blockId": "b"},
        {"blockId": "b", "status": "archived", "resolvableMajor": 2},
        {"resolvableMajor": 2},
    ],
)
def test_a_block_without_a_usable_major_is_refused(config):
    with pytest.raises(NamespaceNoUsableMajor):
        require_usable_block("ns", config)


def test_a_usable_block_returns_its_major():
    assert require_usable_block("ns", {"blockId": "b", "resolvableMajor": 4}) == 4


def test_a_non_integer_major_is_unreadable_not_absent():
    with pytest.raises(TypeError):
        usable_major({"resolvableMajor": "2"})


def test_wrong_scope_is_a_422_with_its_code_and_field():
    err = NamespaceWrongScope("embedded.exif", "representation", "asset")
    assert (err.status_code, err.error_code, err.field) == (
        422,
        "METADATA_NAMESPACE_WRONG_SCOPE",
        "embedded.exif",
    )


def test_a_refused_scope_raises():
    with pytest.raises(NamespaceWrongScope):
        require_scope("embedded.exif", {"scope": "representation"}, refused="representation")


def test_an_asset_scope_passes_the_asset_rule():
    require_scope("acme.shots", {"scope": "asset"}, refused="representation")


def test_a_config_with_no_scope_passes():
    require_scope("acme.shots", {}, refused="representation")
    require_scope("acme.shots", {"scope": None}, expected="entity")


def test_an_expected_scope_other_than_the_block_scope_raises():
    with pytest.raises(NamespaceWrongScope):
        require_scope("acme.shots", {"scope": "asset"}, expected="entity")
    require_scope("acme.person", {"scope": "entity"}, expected="entity")
