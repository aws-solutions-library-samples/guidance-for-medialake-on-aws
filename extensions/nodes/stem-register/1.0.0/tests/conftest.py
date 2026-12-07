"""Pytest path setup for the stem-register node tests.

Puts the node ``src/`` and the real ``node-middleware-python`` layer on ``sys.path``
(layer first) so ``from node_middleware import ...`` and ``from handler import ...``
resolve without installing anything — the same arrangement the built Lambda has, where
the handler and the layer both sit flat on the import path.
"""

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
