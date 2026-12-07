"""Shared test setup for the Collections domain test suite.

The Collections Lambda runs with ``backend/src/collections`` as its code root
and ``backend/src/collections/api`` as the handler's directory, so the modules
use bare imports (``from domain.services import CollectionsService``,
``from routes import manage_collections``, ``from models import ...``). This
conftest reproduces that layout at test time by putting ``backend/src``,
``backend/src/collections`` and ``backend/src/collections/api`` on ``sys.path``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Fail-fast environment variables read by the route modules at import time.
os.environ.setdefault("COLLECTIONS_TABLE_NAME", "test-collections-api")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

_src = Path(__file__).resolve().parents[2] / "src"
_collections_src = _src / "collections"
_collections_api = _collections_src / "api"

for _p in (str(_src), str(_collections_src), str(_collections_api)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
