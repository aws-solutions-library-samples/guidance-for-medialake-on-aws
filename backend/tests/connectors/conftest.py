"""Pytest configuration for connectors tests.

Adds ``backend/src/connectors`` to ``sys.path`` so bare ``from infra.*`` /
``from domain.*`` imports resolve the same way they do in the Lambda runtime,
where the domain-connectors layer unpacks ``infra/`` + ``domain/`` at
``/opt/python/`` (top level). Without this, modules that use the runtime import
convention (e.g. ``from infra.connector_event_source import ...``) fail to
import under test even though ``backend/src`` is already on the path for the
fully-qualified ``connectors.*`` form.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Naming inputs are REQUIRED by the runtime (no fallback — see
# ConnectorResourceNames.from_env()). Several API route modules construct
# gateways at import time, so tests must provide the variables before
# importing handlers. The values mirror the pre-strict defaults the test
# expectations were written against.
os.environ.setdefault("RESOURCE_PREFIX", "ml")
os.environ.setdefault("ENVIRONMENT", "dev")
# Same-account connector roles are created under the stack-owned boundary and the
# provisioner refuses to write one without it. Tests
# that check the missing-variable path unset it with monkeypatch.
os.environ.setdefault(
    "CONNECTOR_ROLE_BOUNDARY_ARN",
    "arn:aws:iam::123456789012:policy/ml-dev-connector-role-boundary",
)

_connectors_src = str(Path(__file__).resolve().parents[2] / "src" / "connectors")
if _connectors_src not in sys.path:
    sys.path.insert(0, _connectors_src)
