"""Test configuration for websocket_transport.

The Lambda asset root is this package directory (``backend/src/websocket_transport``),
so runtime imports are rooted here: ``transport.*``, ``ws.*``, ``authz.*``.
Put the package directory on ``sys.path`` so tests import modules exactly the
way the Lambda runtime does.
"""

from __future__ import annotations

import os
import sys

# Powertools metrics decorators require a namespace; set benign test defaults
# before any handler module (which instantiates Metrics at import) is imported.
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "MediaLake/Test")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "websocket-transport-test")

_PKG_DIR = os.path.dirname(os.path.abspath(__file__)) + "/.."
sys.path.insert(0, os.path.abspath(_PKG_DIR))
