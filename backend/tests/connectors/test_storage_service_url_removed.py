"""The dormant ``STORAGE_SERVICE_URL`` plumbing is gone.

The separate storage service was never built; its quota-check hook was a no-op
gated behind ``if STORAGE_SERVICE_URL:`` in the worker. This test guards that the
connector provisioner and the manage-connectors route no longer thread
``STORAGE_SERVICE_URL`` into the per-connector Lambda environment.

"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Path setup — import from backend/src/connectors (mirror existing tests).
# ---------------------------------------------------------------------------
_connectors_src = str(Path(__file__).resolve().parent.parent.parent / "src" / "connectors")
_connectors_api = str(Path(_connectors_src) / "api")
sys.path = [
    p
    for p in sys.path
    if not (
        p.endswith("/src/indexes")
        or p.endswith("/src/config")
        or p.endswith("/src/assets")
        or p.endswith("/src/tenants")
        or p.endswith("/src/users")
        or p.endswith("/src/me")
    )
]
for _p in (_connectors_api, _connectors_src):
    if _p not in sys.path:
        sys.path.insert(0, _p)

for _mod_name in list(sys.modules):
    if _mod_name.startswith(("domain.", "domain", "api.", "infra.", "provisioner")):
        del sys.modules[_mod_name]

from provisioner import ConnectorProvisioner  # noqa: E402

_PROVISIONER_PATH = Path(_connectors_src) / "api" / "provisioner.py"
_MANAGE_CONNECTORS_PATH = Path(_connectors_src) / "api" / "routes" / "manage_connectors.py"


class TestStorageServiceUrlRemoved:
    """STORAGE_SERVICE_URL plumbing removed from active code."""

    def test_provision_connector_has_no_storage_service_url_param(self):
        sig = inspect.signature(ConnectorProvisioner.provision_connector)
        assert "storage_service_url" not in sig.parameters
        # The sibling asset-service plumbing is unrelated and must remain.
        assert "asset_service_url" in sig.parameters

    def test_provisioner_source_has_no_storage_service_url(self):
        src = _PROVISIONER_PATH.read_text()
        assert "STORAGE_SERVICE_URL" not in src
        assert "storage_service_url" not in src

    def test_manage_connectors_source_has_no_storage_service_url(self):
        src = _MANAGE_CONNECTORS_PATH.read_text()
        assert "STORAGE_SERVICE_URL" not in src
        assert "storage_service_url" not in src
