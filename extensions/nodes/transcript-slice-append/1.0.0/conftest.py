"""Test harness for the transcript-slice-append node (1.0.0).

Adds the node's ``src/`` and the ``node-middleware-python`` layer to
``sys.path`` at collection time so ``from handler import ...`` and
``from node_middleware import ...`` resolve against the REAL layer — no
``sys.modules`` mocking, so a change to the middleware contract breaks these
tests instead of passing against a stub.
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
