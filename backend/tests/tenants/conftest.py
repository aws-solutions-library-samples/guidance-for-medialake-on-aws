"""Shared test fixtures for Tenants Service tests."""

import os
import sys

# Add the tenants domain root to sys.path so bare imports within the domain resolve.
# This is needed because tenants/infra/repository.py uses `from domain.events import ...`.
_TENANTS_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "src", "tenants")
)
if _TENANTS_ROOT not in sys.path:
    sys.path.insert(0, _TENANTS_ROOT)

# Ensure other domain roots don't shadow this domain's bare 'api' package
_src_dir = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "src"))
for _other in ("me", "users"):
    _other_root = os.path.join(_src_dir, _other)
    while _other_root in sys.path:
        sys.path.remove(_other_root)
