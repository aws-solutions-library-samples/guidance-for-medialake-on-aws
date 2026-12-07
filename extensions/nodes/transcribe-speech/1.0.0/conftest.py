"""Put ``src/`` and the middleware layer on the path, as every node suite does."""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.join(_HERE, "src")
_LAYER = os.path.abspath(
    os.path.join(_HERE, *([".."] * 4), "layers", "node-middleware-python", "python")
)

for path in (_SRC, _LAYER):
    if os.path.isdir(path) and path not in sys.path:
        sys.path.insert(0, path)
