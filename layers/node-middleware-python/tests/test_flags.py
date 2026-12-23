"""read_flag: the text "false" is never on, and an unreadable value fails the step."""

from __future__ import annotations

import pytest
from medialake_node_core.errors import NodePermanentError
from medialake_node_core.flags import read_flag


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (True, True),
        (False, False),
        ("true", True),
        ("TRUE", True),
        (" False ", False),
        ("false", False),
    ],
)
def test_booleans_and_their_text_are_read(raw, expected):
    assert read_flag({"x": raw}, "x") is expected


@pytest.mark.parametrize("raw", [None, "", "  "])
def test_unset_takes_the_default(raw):
    assert read_flag({"x": raw}, "x", True) is True
    assert read_flag({}, "x") is False


@pytest.mark.parametrize("raw", ["yes", "1", 1, 0, "on", [], {}, "None"])
def test_anything_else_fails_the_step(raw):
    with pytest.raises(NodePermanentError, match="x must be true or false"):
        read_flag({"x": raw}, "x")
