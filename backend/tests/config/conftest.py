"""Shared test fixtures for config-domain tests.

Naming inputs are REQUIRED by the runtime (no fallback — see
``shared_utilities.config_utils.get_env(required=True)`` call sites in the
satellite workers). Several worker modules read them at import time, so tests
must provide the variables before importing handlers. The values mirror the
pre-strict defaults the test expectations were written against.
"""

import os
import sys
from pathlib import Path

os.environ.setdefault("RESOURCE_PREFIX", "ml")
os.environ.setdefault("ENVIRONMENT", "dev")

# The consolidated inter-service base URL (shared_utilities/service_urls.py).
# The schema-gateway suites exercise discovery THROUGH that gateway, and with the
# variable unset the gateway logs "Platform API base URL is not configured" and
# returns nothing — so the tests read as a broken catalog rather than an
# unconfigured one (9 failures that never reached their assertions).
#
# Scoped to this domain ON PURPOSE, not the root conftest: pipelines has a test
# that asserts the UNCONFIGURED path short-circuits and names this variable, and a
# global default silently invalidated it. A syntactically valid but unroutable
# host, so anything that actually dials out is obvious.
os.environ.setdefault("PLATFORM_API_BASE_URL", "https://platform-api.test.invalid/v1")

# Make the flat, Lambda-style imports inside the route modules resolvable.
#
# ``src/config/api/routes/*.py`` do ``from handler import app, tracer`` because at
# runtime Lambda unpacks the function at /var/task with no package nesting, so
# ``handler.py`` sits at top level. Tests that import a route module directly
# (the satellite suites) therefore need ``src/config/api`` on the path or they
# die at import with "No module named 'handler'" — 37 failures across the
# satellite/health/forwarding suites, none of which reached an assertion.
#
# Appended, not prepended: several config suites import through the PACKAGE path
# (``config.api.models``), and putting this directory first would let its
# top-level ``models.py``/``repository.py`` shadow same-named modules those
# imports expect to resolve elsewhere. Safe within this domain because the CI
# runner gives each domain its own pytest process.
_config_api = str(Path(__file__).resolve().parents[2] / "src" / "config" / "api")
if _config_api not in sys.path:
    sys.path.append(_config_api)
