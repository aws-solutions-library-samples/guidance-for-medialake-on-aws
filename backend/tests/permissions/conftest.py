import os
import sys

_PERMISSIONS_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "src", "permissions")
)
_WORKER_ROOT = os.path.normpath(
    os.path.join(_PERMISSIONS_ROOT, "workers", "resolve_team_permissions")
)
# backend/src/permissions/api — so the API route modules' Lambda-style bare
# imports (``from handler import app``, ``from routes.X import ...``) resolve in
# tests, matching the runtime where the handler code root is .../permissions/api/.
_API_ROOT = os.path.normpath(os.path.join(_PERMISSIONS_ROOT, "api"))
for p in (_PERMISSIONS_ROOT, _WORKER_ROOT, _API_ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)
