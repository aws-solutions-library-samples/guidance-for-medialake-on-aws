"""Pytest path setup for the classify-entities-web node tests."""

import os
import sys

_ROOT = os.path.dirname(__file__)
_SRC = os.path.abspath(os.path.join(_ROOT, "..", "src"))
_LAYER = os.path.abspath(
    os.path.join(
        _ROOT,
        "..",
        "..",
        "..",
        "..",
        "..",
        "layers",
        "node-middleware-python",
        "python",
    )
)

for _p in (_LAYER, _SRC):
    if _p not in sys.path:
        sys.path.insert(0, _p)
