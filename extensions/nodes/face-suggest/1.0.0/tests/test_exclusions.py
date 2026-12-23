"""``exclusions.py`` is copied verbatim into face-suggest and face-resolve.

The rule's cases (person-faces D-4) are tested once, in
``face-resolve/1.0.0/tests/test_exclusions.py``. This check keeps the two copies equal,
which is what lets that one test file cover both nodes.
"""

from __future__ import annotations

import pathlib


def test_the_exclusions_module_is_the_same_as_face_resolves():
    here = pathlib.Path(__file__).resolve().parents[1]
    other = here.parents[1] / "face-resolve" / here.name / "src" / "exclusions.py"
    assert (here / "src" / "exclusions.py").read_bytes() == other.read_bytes()
