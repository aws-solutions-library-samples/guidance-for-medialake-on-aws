"""Unit tests for ConfigRepository.

Tests collection type queries and default initialization.
Uses Moto for DynamoDB mocking.

Note: tenant CRUD tests were removed — tenant CRUD/lifecycle is
owned solely by the dedicated tenants service (``backend/src/tenants/``).
``initialize_defaults`` now seeds only the system collection types; the
default *tenant* record is seeded by the deploy-time CDK custom resource in
``infra/stacks/config_service_stack.py`` (covered by test_config_service_stack).
"""

import sys
from pathlib import Path

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

# Import bootstrap (order-independent). The config Lambda uses bare imports
# (``from repository import ...`` -> ``from domain.models import ...``), so both
# ``backend/src/config`` (for the ``domain`` package) and
# ``backend/src/config/api`` (for ``repository``) must be importable. Resolve
# them absolutely from the repo root so this test does not depend on cwd or on
# another test having seeded sys.path first.
_REPO_ROOT = Path(__file__).resolve().parents[3]
for _p in (
    _REPO_ROOT / "backend" / "src" / "config",
    _REPO_ROOT / "backend" / "src" / "config" / "api",
):
    _s = str(_p)
    if _s not in sys.path:
        sys.path.insert(0, _s)


def _config_repo(table_name: str = "test-config"):
    # ``repository`` and ``domain.models`` are top-level names other suites in
    # this process bind to their own code: a suite may install
    # a stub ``domain.models`` at collection time, and
    # ``test_connector_provisioner`` prepends ``backend/src/connectors/api`` to
    # sys.path — which makes a bare ``import repository`` resolve to the
    # CONNECTORS repository ("cannot import name 'ConfigRepository'").
    #
    # So both sys.modules and sys.path have to be scoped: put the config Lambda's
    # roots first and drop the cached names for the duration of this import, then
    # restore everything. Purging permanently is not safe — the stubs other
    # modules install at collection time must survive until their tests run.
    saved_modules = {
        name: sys.modules.pop(name, None) for name in ("repository", "domain", "domain.models")
    }
    saved_path = list(sys.path)
    sys.path[:0] = [
        str(_REPO_ROOT / "backend" / "src" / "config"),
        str(_REPO_ROOT / "backend" / "src" / "config" / "api"),
    ]
    try:
        from repository import ConfigRepository
    finally:
        sys.path[:] = saved_path
        for name, module in saved_modules.items():
            if module is not None:
                sys.modules[name] = module
            else:
                sys.modules.pop(name, None)

    return ConfigRepository(table_name)


def _make_config_table(name: str = "test-config"):
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


class TestInitializeDefaults:
    """Tests for system collection type initialization."""

    @mock_aws
    def test_initialize_creates_system_collection_types(self, monkeypatch):
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        _make_config_table()

        repo = _config_repo()
        results = repo.initialize_defaults()

        assert len(results["collectionTypes"]) == 3
        assert "ct-system-general" in results["collectionTypes"]
        assert "ct-system-project" in results["collectionTypes"]
        assert "ct-system-archive" in results["collectionTypes"]

    @mock_aws
    def test_initialize_does_not_seed_tenant(self, monkeypatch):
        """Regression: config initialize_defaults must NOT create tenants.

        Tenant seeding is the deploy-time CDK custom resource's job.
        The runtime config repository only seeds collection types now.
        """
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        table = _make_config_table()

        repo = _config_repo()
        results = repo.initialize_defaults()

        # No "tenant" key surfaced, and no TENANT#default/CONFIG record written.
        assert "tenant" not in results
        resp = table.get_item(Key={"PK": "TENANT#default", "SK": "CONFIG"})
        assert resp.get("Item") is None

    @mock_aws
    def test_initialize_is_idempotent(self, monkeypatch):
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        _make_config_table()

        repo = _config_repo()

        # Run twice — should not raise, and collection types stay stable.
        repo.initialize_defaults()
        results2 = repo.initialize_defaults()

        # Second run finds the collection types already exist (idempotent skip).
        assert results2["collectionTypes"] == []


class TestUpdateSystemSettings:
    """Platform "tenant defaults" writes — the flags new tenants inherit."""

    @mock_aws
    def test_it_creates_the_record_when_absent(self, monkeypatch):
        """A deployment that has never written settings must still accept a toggle."""
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        _make_config_table()
        repo = _config_repo()

        result = repo.update_system_settings(
            "default", {"feature_flags": {"api_keys": False}}, actor="admin@example.com"
        )

        assert result.feature_flags.api_keys is False

    @mock_aws
    def test_an_update_does_not_clobber_a_flag_it_was_not_given(self, monkeypatch):
        """The regression this method's UpdateExpression exists to prevent.

        Read-modify-write loses concurrent edits: two admins toggling two
        DIFFERENT flags each write their own stale copy of the other's flag, and
        the later write silently reverts it. Interleaving the reads here — both
        callers observe the original state before either writes — reproduces that
        race deterministically, without threads.
        """
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        _make_config_table()
        repo = _config_repo()

        # Both flags start true (model defaults).
        repo.update_system_settings("default", {"feature_flags": {}})

        # Admin A reads, Admin B reads, then both write different flags.
        repo.get_system_settings("default")
        repo.get_system_settings("default")
        repo.update_system_settings("default", {"feature_flags": {"semantic_search": False}})
        result = repo.update_system_settings("default", {"feature_flags": {"api_keys": False}})

        # Both changes survive. Under the old put_item merge the second write
        # would have restored semantic_search to True.
        assert result.feature_flags.semantic_search is False
        assert result.feature_flags.api_keys is False
        # Untouched flag keeps its default.
        assert result.feature_flags.workflow_canvas is True

    @mock_aws
    def test_a_none_value_is_not_written(self, monkeypatch):
        """Absent (None) means "not supplied", not "set to null"."""
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        _make_config_table()
        repo = _config_repo()

        repo.update_system_settings("default", {"feature_flags": {"api_keys": False}})
        result = repo.update_system_settings(
            "default", {"feature_flags": {"api_keys": None, "workflow_canvas": False}}
        )

        assert result.feature_flags.api_keys is False
        assert result.feature_flags.workflow_canvas is False


class TestReadSystemSettings:
    """GET /config/system on a deployment that has never saved tenant defaults."""

    @mock_aws
    def test_a_fresh_install_reads_the_defaults(self, monkeypatch):
        """No record yet: the platform's defaults, not nothing.

        Returning {} here makes the Tenant Defaults page show "could not be loaded" on
        every new deployment.
        """
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        _make_config_table()
        repo = _config_repo()

        assert repo.get_system_settings("default") is None
        settings = repo.read_system_settings("default")

        assert settings.feature_flags.semantic_search is True
        assert settings.feature_flags.workflow_canvas is True
        assert settings.feature_flags.api_keys is True

    @mock_aws
    def test_a_saved_record_wins_over_the_defaults(self, monkeypatch):
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        _make_config_table()
        repo = _config_repo()
        repo.update_system_settings("default", {"feature_flags": {"semantic_search": False}})

        settings = repo.read_system_settings("default")

        assert settings.feature_flags.semantic_search is False
        assert settings.feature_flags.api_keys is True
