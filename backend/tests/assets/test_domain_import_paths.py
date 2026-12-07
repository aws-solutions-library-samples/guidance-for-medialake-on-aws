"""Verify assets domain import paths resolve correctly for domain layer packaging.

After migration to per-domain Lambda Layers, shared code lives in the layer
at /opt/python/ (domain/ + infra/) while handler code lives in the Lambda ZIP.
These tests verify the file structure supports the expected import paths.

"""

import importlib
import os

# The conftest.py already adds backend/src/assets to sys.path,
# simulating the Lambda runtime where /opt/python/ (layer) and
# /var/task/ (handler ZIP) are both on PYTHONPATH.

_ASSETS_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "src", "assets")
)


class TestDomainImports:
    """Domain.* imports resolve from the domain layer."""

    def test_domain_models_importable(self):
        """from domain.models import AssetCore should resolve."""
        mod = importlib.import_module("domain.models")
        assert hasattr(mod, "AssetCore")

    def test_domain_events_importable(self):
        """from domain.events import ... should resolve."""
        mod = importlib.import_module("domain.events")
        assert mod is not None

    def test_domain_services_importable(self):
        """from domain.services import ... should resolve."""
        mod = importlib.import_module("domain.services")
        assert mod is not None

    def test_domain_validation_importable(self):
        """from domain.validation import ... should resolve."""
        mod = importlib.import_module("domain.validation")
        assert mod is not None


class TestInfraImports:
    """Infra.* imports resolve from the domain layer."""

    def test_infra_repositories_importable(self):
        """from infra.repositories import AssetRepository should resolve."""
        mod = importlib.import_module("infra.repositories")
        assert hasattr(mod, "AssetRepository")


class TestHandlerLocalImports:
    """Handler-local imports resolve from handler directory."""

    def test_api_handler_importable(self):
        """api.handler module should be importable."""
        mod = importlib.import_module("api.handler")
        assert hasattr(mod, "handler")

    def test_worker_index_assets_logic_importable(self):
        """workers.index_assets.logic module should be importable."""
        mod = importlib.import_module("workers.index_assets.logic")
        assert hasattr(mod, "process_event")

    def test_worker_index_assets_models_importable(self):
        """workers.index_assets.models (worker-local) should be importable."""
        mod = importlib.import_module("workers.index_assets.models")
        assert hasattr(mod, "AssetIndexDocument")

    def test_worker_index_assets_search_gateway_importable(self):
        """workers.index_assets.search_gateway (worker-local) should be importable."""
        mod = importlib.import_module("workers.index_assets.search_gateway")
        assert hasattr(mod, "index_asset")


class TestFileStructure:
    """Lambda ZIP shall NOT contain domain/ or infra/ directories.

    Verify the expected directory structure exists for domain layer packaging.
    """

    def test_domain_directory_exists(self):
        """backend/src/assets/domain/ must exist for layer packaging."""
        assert os.path.isdir(os.path.join(_ASSETS_ROOT, "domain"))

    def test_infra_directory_exists(self):
        """backend/src/assets/infra/ must exist for layer packaging."""
        assert os.path.isdir(os.path.join(_ASSETS_ROOT, "infra"))

    def test_domain_has_init(self):
        """domain/ must have __init__.py for Python package resolution."""
        assert os.path.isfile(os.path.join(_ASSETS_ROOT, "domain", "__init__.py"))

    def test_infra_has_init(self):
        """infra/ must have __init__.py for Python package resolution."""
        assert os.path.isfile(os.path.join(_ASSETS_ROOT, "infra", "__init__.py"))

    def test_api_directory_exists(self):
        """backend/src/assets/api/ must exist for handler ZIP."""
        assert os.path.isdir(os.path.join(_ASSETS_ROOT, "api"))

    def test_workers_directory_exists(self):
        """backend/src/assets/workers/ must exist for handler ZIPs."""
        assert os.path.isdir(os.path.join(_ASSETS_ROOT, "workers"))
