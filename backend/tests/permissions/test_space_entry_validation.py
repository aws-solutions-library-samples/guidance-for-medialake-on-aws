"""The permission-set validator accepts ``spaces.<id>:open`` for a well-formed Space id."""

import pytest
from domain.validation import validate_permission_string, validate_permissions_dict


@pytest.mark.parametrize(
    "permission",
    [
        "spaces.agents:open",
        "spaces.console:open",
        "spaces.feed-triage:open",
        "spaces.a1:open",
        "spaces.shell-two:open",
        "spaces.*:open",
        "spaces:open",
    ],
)
def test_well_formed_entry_permission_is_valid(permission: str) -> None:
    validate_permission_string(permission)


@pytest.mark.parametrize(
    "permission",
    [
        "spaces.Agents:open",
        "spaces.AGENTS:open",
        "spaces.:open",
        "spaces.agents.x:open",
        "spaces.agents/x:open",
        "spaces..:open",
        "spaces.%2e%2e:open",
        "spaces.-agents:open",
        "spaces.agents-:open",
        "spaces.agents:nope",
        "spaces.agents x:open",
        "spaces.0agents:open",
        "spaces.shell:open",
    ],
)
def test_malformed_entry_permission_is_rejected(permission: str) -> None:
    with pytest.raises(ValueError):
        validate_permission_string(permission)


def test_permissions_dict_with_a_space_entry_is_valid() -> None:
    validate_permissions_dict({"spaces.agents:open": True})


def test_a_space_prefix_pattern_is_not_a_second_resource_family() -> None:
    # Only ``spaces.<id>`` is a pattern; no other prefix gains one.
    with pytest.raises(ValueError):
        validate_permission_string("notaresource.agents:open")


def test_space_id_length_bounds_come_from_the_manifest_model() -> None:
    from shared_utilities.space_manifest import SPACE_ID_MAX_LENGTH, SPACE_ID_MIN_LENGTH

    assert (SPACE_ID_MIN_LENGTH, SPACE_ID_MAX_LENGTH) == (2, 32)


def test_one_character_space_id_is_rejected() -> None:
    # The manifest and the frontend need two characters; the validator agrees.
    with pytest.raises(ValueError):
        validate_permission_string("spaces.a:open")
    validate_permission_string("spaces.ab:open")


def test_space_id_of_32_characters_is_valid_and_33_is_rejected() -> None:
    validate_permission_string(f"spaces.{'a' * 32}:open")
    with pytest.raises(ValueError):
        validate_permission_string(f"spaces.{'a' * 33}:open")
