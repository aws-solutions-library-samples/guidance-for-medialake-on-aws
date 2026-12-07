"""Worker-local test harness for the tams 1.0.0 connector.

In Lambda the code root is ``src/`` and the shared-utilities layer is on the path, so
modules import each other bare (``from observe import ...``) and the TAMS client as
``shared_utilities.tams``. The monorepo's ``backend/conftest.py`` puts ``backend/src``
first, so this worker's paths — and the repository's shared-utilities source, which the
deployed layer is built from — are prepended at conftest load, before collection.
"""

from __future__ import annotations

import sys
from pathlib import Path

VERSION_ROOT = Path(__file__).resolve().parent
REPO_ROOT = VERSION_ROOT.parents[3]

for path in (
    REPO_ROOT / "layers" / "shared-utilities" / "python",
    VERSION_ROOT,
    VERSION_ROOT / "src",
):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
