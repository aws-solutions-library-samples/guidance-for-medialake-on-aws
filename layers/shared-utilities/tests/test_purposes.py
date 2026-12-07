"""The shared first-level purpose vocabulary the assets and schema services both read."""

from shared_utilities.purposes import PURPOSE_TYPE_VALUES, PurposeType


def test_the_values_are_the_enum_members() -> None:
    assert {member.value for member in PurposeType} == PURPOSE_TYPE_VALUES


def test_the_first_level_is_pinned() -> None:
    """Schema mounts store these strings; renaming one orphans every mount that names it."""
    assert {
        "source",
        "master",
        "proxy",
        "stem",
        "still",
        "text",
        "analysis",
    } == PURPOSE_TYPE_VALUES
