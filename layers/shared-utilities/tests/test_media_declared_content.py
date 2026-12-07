"""The declared-content table (live-source)."""

import pytest
from shared_utilities.media.declared_content import (
    CONTENT_VALUES,
    DECLARED_CONTENT,
    declared_content,
    first_declared_content,
)


@pytest.mark.parametrize(
    ("label", "content"),
    (
        ("Dialogue", "dialogue"),
        ("DX", "dialogue"),
        ("dialog", "dialogue"),
        ("  Music ", "music"),
        ("SFX", "effects"),
        ("Full  Mix", "mix"),
        ("Audio Description", "description"),
        ("AD", "description"),
        ("commentary", "commentary"),
    ),
)
def test_declared_names_map_to_content(label, content):
    assert declared_content(label) == content


@pytest.mark.parametrize("label", ("Dialogue stem", "C", "Centre", "L", "", None, 3, "English"))
def test_anything_else_sets_no_content(label):
    assert declared_content(label) is None


def test_every_content_value_is_in_the_shape_s_vocabulary():
    assert set(DECLARED_CONTENT.values()) <= CONTENT_VALUES


def test_the_first_declared_value_wins():
    assert first_declared_content([None, "Main", "Effects", "Music"]) == ("Effects", "effects")
    assert first_declared_content(["Main"]) is None
