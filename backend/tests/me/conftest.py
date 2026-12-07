"""Shared test fixtures for Me Service tests."""

import os
import sys

# Add the me domain root to sys.path so bare imports within the domain resolve.
_ME_ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "src", "me"))
if _ME_ROOT not in sys.path:
    sys.path.insert(0, _ME_ROOT)

# The Me repository uses ``from models import ...`` (no package prefix) because
# models.py lives alongside repository.py under backend/src/me/api (matching the
# Lambda runtime layout where the handler root IS backend/src/me/api). Add that
# directory so the bare import resolves.
_ME_API = os.path.join(_ME_ROOT, "api")
if _ME_API not in sys.path:
    sys.path.insert(0, _ME_API)

# Ensure other domain roots don't shadow this domain's bare 'api'/'models' packages.
_src_dir = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "src"))
for _other in ("tenants", "users"):
    _other_root = os.path.join(_src_dir, _other)
    while _other_root in sys.path:
        sys.path.remove(_other_root)
    _other_api = os.path.join(_other_root, "api")
    while _other_api in sys.path:
        sys.path.remove(_other_api)
