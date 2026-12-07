"""Test harness for the segment-window node (1.0.1).

Adds the node's ``src/`` and the ``node-middleware-python`` layer to ``sys.path`` at
collection time so ``import handler`` / ``import polling`` / ``import segmentation`` and
``from node_middleware import ...`` resolve.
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

for _path in (_LAYER, _SRC):
    if _path not in sys.path:
        sys.path.insert(0, _path)
