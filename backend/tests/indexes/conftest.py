"""Shared pytest configuration for Indexes domain tests.

Adds ``backend/src/indexes`` to ``sys.path`` so bare-name imports like
``from domain.models import ...`` and ``from handler import ...`` used inside
the Indexes domain code (to mirror the Lambda runtime layout where the domain
root IS on ``sys.path``) resolve correctly during test collection and
execution.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Root indexes source directory — matches the Lambda runtime layout.
_INDEXES_SRC = Path(__file__).resolve().parent.parent.parent / "src" / "indexes"
_INDEXES_API = _INDEXES_SRC / "api"

for p in (str(_INDEXES_SRC), str(_INDEXES_API)):
    if p not in sys.path:
        sys.path.insert(0, p)

# Default env vars required by route modules at import time.
os.environ.setdefault("CONFIG_TABLE_NAME", "test-config-table")
os.environ.setdefault("OPENSEARCH_ENDPOINT", "https://test-os.us-east-1.es.amazonaws.com")
os.environ.setdefault("EVENT_BUS_NAME", "test-event-bus")
os.environ.setdefault("S3_VECTOR_BUCKET_NAME", "test-vector-bucket")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "indexes-test")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")
