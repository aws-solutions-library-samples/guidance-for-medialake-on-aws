"""Test harness for the analyze-video node (1.1.1).

Adds the node's ``src/`` (so ``from handler import ...`` resolves) and the
``node-middleware-python`` layer (so the handler's ``from node_middleware
import ...`` resolves) to ``sys.path`` at collection time — before any import
runs during test collection. Mirrors the image-generation node harness.
"""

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

# Layer first so `from node_middleware import ...` (in src/handler.py) resolves;
# src so `from handler import ...` resolves.
for _path in (_LAYER, _SRC):
    if _path not in sys.path:
        sys.path.insert(0, _path)
