"""Pytest path setup for the audio-normalize-fargate node tests.

Puts ``audio-normalize``'s ``src/`` (the handler this node's image runs; it has none
of its own) and the real ``node-middleware-python`` layer on
``sys.path`` (layer first) so ``from node_middleware import ...`` and
``from handler import ...`` resolve without installing anything.
"""

import os
import sys

_ROOT = os.path.dirname(__file__)
_SRC = os.path.abspath(os.path.join(_ROOT, "..", "..", "..", "audio-normalize", "1.0.0", "src"))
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
