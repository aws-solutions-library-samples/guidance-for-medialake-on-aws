"""Test harness for wait-for-callback (1.1.1): node src, node middleware and shared-utilities."""

import os
import sys

_ROOT = os.path.dirname(__file__)
_REPO = os.path.abspath(os.path.join(_ROOT, "..", "..", "..", ".."))
for _path in (
    os.path.join(_REPO, "layers", "shared-utilities", "python"),
    os.path.join(_REPO, "layers", "node-middleware-python", "python"),
    os.path.join(_ROOT, "src"),
):
    if _path not in sys.path:
        sys.path.insert(0, _path)
