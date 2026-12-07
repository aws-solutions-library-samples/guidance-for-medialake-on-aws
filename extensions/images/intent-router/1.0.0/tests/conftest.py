"""Import path for the intent-router tests.

In the built image, ``handler.py``, ``model_loader.py``, ``routing.py`` and ``prompt.md``
all sit flat on ``LAMBDA_TASK_ROOT``, so ``handler`` can ``import routing`` and
``model_loader`` can find the prompt beside itself. This reproduces that one flat path so
the tests exercise the same imports the container does rather than a rearranged copy.

``llama_cpp`` is deliberately NOT stubbed here. Both modules that need it import it lazily
inside the functions that use it, so everything worth testing is reachable without the
native library — which is the point of that structure, and asserting it stays true is one
of the tests.

"""

from __future__ import annotations

import sys
from pathlib import Path

_IMAGE_ROOT = Path(__file__).resolve().parents[1]

_SRC = str(_IMAGE_ROOT / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
