"""``cooccurrence.py`` is the same module in assign-hour-faces and assign-asset-faces.

Its cases are tested once, in ``assign-asset-faces/1.0.0/tests/test_cooccurrence.py``.
This check keeps the two copies equal (compared as syntax trees, so formatting may
differ), which is what lets that one test file cover both nodes.
"""

from __future__ import annotations

import ast
import pathlib


def test_the_cooccurrence_module_is_the_same_as_assign_asset_faces():
    here = pathlib.Path(__file__).resolve().parents[1]
    other = here.parents[1] / "assign-asset-faces" / here.name / "src" / "cooccurrence.py"
    mine = ast.dump(ast.parse((here / "src" / "cooccurrence.py").read_text()))
    assert mine == ast.dump(ast.parse(other.read_text()))
