"""Worker-local test harness for the s3 connector.

These tests import ``from src.handler import ...`` and the handler in turn does
bare ``from classifier import ...`` / ``from prefix_filter import ...`` (Lambda
packages this worker's ``src/`` as the code root, so bare imports work natively).

Under the monorepo, the root ``backend/conftest.py`` inserts ``backend/src`` at the
front of ``sys.path``. The name ``src`` therefore resolves to the *namespace*
package ``backend/src`` — which has no ``handler`` submodule — yielding
``AttributeError: module 'src' has no attribute 'handler'`` and
``ModuleNotFoundError: No module named 'classifier'`` (even the untouched 1.1.0
tests fail to import this way: 8 failed on import, verified).

Fix: insert this worker's own root (so ``src`` resolves here first, with an
``src/__init__.py`` making it a regular package that wins over the namespace one)
and this worker's ``src/`` (so the bare ``classifier`` / ``prefix_filter`` imports
resolve). Done at conftest load — before any ``src.*`` import during collection.
Mirrors the path-prepend approach used by the already-landed asset/satellite
harness fixes (commit 60bec10).
"""

import os
import sys

_WORKER_ROOT = os.path.dirname(__file__)
_WORKER_SRC = os.path.join(_WORKER_ROOT, "src")

# Worker src first so bare `from classifier import ...` (in src/handler.py) resolves.
if _WORKER_SRC not in sys.path:
    sys.path.insert(0, _WORKER_SRC)

# Worker root first so `from src.handler import ...` resolves to THIS worker's
# package, not the monorepo `backend/src` namespace package.
if _WORKER_ROOT not in sys.path:
    sys.path.insert(0, _WORKER_ROOT)
