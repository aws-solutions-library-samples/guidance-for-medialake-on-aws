"""Put the node's ``src`` and both Lambda layers on the path, as the Lambda has them."""

from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
_REPO = _HERE.parents[5]
for path in (
    _HERE.parents[1] / "src",
    _REPO / "layers" / "node-middleware-python" / "python",
    _REPO / "layers" / "shared-utilities" / "python",
):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
