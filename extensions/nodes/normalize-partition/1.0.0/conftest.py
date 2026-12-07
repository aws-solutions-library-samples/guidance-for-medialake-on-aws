"""Test harness for the normalize-partition node (1.0.0)."""

import os
import sys

_VERSION_ROOT = os.path.dirname(__file__)
_SRC = os.path.join(_VERSION_ROOT, "src")
_LAYER = os.path.abspath(
    os.path.join(
        _VERSION_ROOT,
        "..",
        "..",
        "..",
        "..",
        "layers",
        "node-middleware-python",
        "python",
    )
)

for _path in (_LAYER, _SRC):
    if _path not in sys.path:
        sys.path.insert(0, _path)
