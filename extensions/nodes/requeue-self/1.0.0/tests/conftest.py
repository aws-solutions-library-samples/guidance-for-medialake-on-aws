"""Put the node ``src/`` and the real middleware and shared-utilities layers on ``sys.path``."""

import os
import sys

_ROOT = os.path.dirname(__file__)
_SRC = os.path.abspath(os.path.join(_ROOT, "..", "src"))
_LAYER = os.path.abspath(
    os.path.join(_ROOT, "..", "..", "..", "..", "..", "layers", "node-middleware-python", "python")
)
_SHARED = os.path.abspath(
    os.path.join(_ROOT, "..", "..", "..", "..", "..", "layers", "shared-utilities", "python")
)

for _p in (_SHARED, _LAYER, _SRC):
    if _p not in sys.path:
        sys.path.insert(0, _p)
