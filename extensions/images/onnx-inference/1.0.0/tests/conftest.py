"""Import path for the onnx-inference tests.

In the built image, `handler.py`, `preprocess.py`, `node_middleware` and
`medialake_node_core` all sit on `LAMBDA_TASK_ROOT`, so `handler` can `import preprocess`
and `preprocess` can `from medialake_node_core import shots`. This reproduces that one
flat path so the tests exercise the same imports the container does, rather than a
rearranged copy of them.

"""

from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
_IMAGE_ROOT = _HERE.parents[1]
_REPO_ROOT = _HERE.parents[5]

for _path in (
    str(_IMAGE_ROOT / "src"),
    str(_REPO_ROOT / "layers" / "node-middleware-python" / "python"),
):
    if _path not in sys.path:
        sys.path.insert(0, _path)
