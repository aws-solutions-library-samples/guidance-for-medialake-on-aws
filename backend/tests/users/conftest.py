"""Shared test fixtures for Users Service tests."""

import os
import sys

# Put backend/src/users/api on sys.path so bare imports (`from handler import app`,
# `from routes import ...`, `from models import ...`) resolve the way the Lambda
# sees them: the code root IS the api/ handler directory.
_USERS_API_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "src", "users", "api")
)
if _USERS_API_ROOT not in sys.path:
    sys.path.insert(0, _USERS_API_ROOT)

# Also add backend/src/users so package-style imports (`api.*`, `domain.*`,
# `infra.*`) resolve.
_USERS_ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "src", "users"))
if _USERS_ROOT not in sys.path:
    sys.path.insert(0, _USERS_ROOT)

# Ensure other domain roots don't shadow this domain's bare 'api' package
_src_dir = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "src"))
for _other in ("tenants", "me"):
    _other_root = os.path.join(_src_dir, _other)
    while _other_root in sys.path:
        sys.path.remove(_other_root)
