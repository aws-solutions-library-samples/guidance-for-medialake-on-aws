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

# The provisioner refuses to write a role policy without the platform-bucket check
# (fail closed), so tests supply it: the same pattern shape the stack builds, and the
# managed intake bucket.
os.environ.setdefault(
    "PLATFORM_BUCKET_ARN_PATTERNS",
    ",".join(
        [
            "arn:aws:s3:::ml-dev-uploads-1234567-*",
            "arn:aws:s3:::ml-dev-reports-1234567-*",
            "arn:aws:s3:::ml-dev-derived-1234567-*",
            "arn:aws:s3:::cdk-*",
        ]
    ),
)
os.environ.setdefault("MANAGED_INTAKE_BUCKET", "ml-dev-uploads-1234567-us-east-1")

_connectors_src = str(Path(__file__).resolve().parents[2] / "src" / "connectors")
if _connectors_src not in sys.path:
    sys.path.insert(0, _connectors_src)
