"""S3 Explorer routes."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"
_CONNECTORS_ROOT = _BACKEND_SRC / "connectors"
_CONNECTORS_API = _CONNECTORS_ROOT / "api"

for _p in (str(_CONNECTORS_API), str(_CONNECTORS_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


class _FakeNotFoundError(Exception):
    status_code = 404


_su_stub = MagicMock()
_su_stub.get_current_context = MagicMock()
_su_stub.json_response = lambda data: data
_su_stub.parse_request_body = lambda app, model: model
_su_exc_stub = MagicMock()
_su_exc_stub.NotFoundError = _FakeNotFoundError
_su_stub.exceptions = _su_exc_stub

sys.modules.setdefault("shared_utilities", _su_stub)
sys.modules.setdefault("shared_utilities.exceptions", _su_exc_stub)
sys.modules.setdefault("shared_utilities.models", MagicMock())

import connectors.api.models as _c_models  # noqa: E402
import connectors.domain as _c_domain  # noqa: E402
import connectors.domain.declaration as _c_declaration  # noqa: E402
import connectors.domain.explorer as _c_explorer  # noqa: E402
import connectors.domain.prefix_scope as _c_prefix  # noqa: E402
import connectors.domain.worker_settings as _c_worker_settings  # noqa: E402
from tests._support.connector_templates import template  # noqa: E402

sys.modules.setdefault("models", _c_models)
sys.modules.setdefault("domain", _c_domain)
sys.modules.setdefault("domain.declaration", _c_declaration)
sys.modules.setdefault("domain.explorer", _c_explorer)
sys.modules.setdefault("domain.prefix_scope", _c_prefix)
sys.modules.setdefault("domain.worker_settings", _c_worker_settings)
_c_domain.explorer = _c_explorer
_c_domain.prefix_scope = _c_prefix

_S3 = _c_declaration.declaration_of(template("s3", "1.0.0"))

_mock_handler = MagicMock()
_mock_handler.app = MagicMock()
_mock_handler.app.get = lambda path: lambda fn: fn
_mock_handler.app.post = lambda path: lambda fn: fn
_mock_handler.app.patch = lambda path: lambda fn: fn
_mock_handler.tracer = MagicMock()
_mock_handler.tracer.capture_method = lambda f: f
_mock_handler.metrics = MagicMock()
_mock_handler.repository = MagicMock()
_mock_handler.declaration_for = lambda _item: _S3
sys.modules["handler"] = _mock_handler

import connectors.api.routes.manage_explorer as manage_explorer  # noqa: E402

#: S3 4.0.0 settings as stored: validated, defaults applied.
_SETTINGS = {
    "bucketName": "media-bucket",
    "uploadPermission": "read_only",
    "prefixFilter": {"include": [], "exclude": []},
    "dedupStrategy": "link_and_review",
}

TENANT = "tenant-1"
CONNECTOR = "conn-1"


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(tenant_id=TENANT, user_id="u", correlation_id="r")


@pytest.fixture(autouse=True)
def _reset():
    manage_explorer.repository = MagicMock()
    manage_explorer.recording = lambda detail_type, performed_by, **kw: (
        (lambda after: []),
        [],
    )
    manage_explorer.connector_outbox = MagicMock()
    manage_explorer.provisioner = MagicMock()
    manage_explorer.get_current_context = _ctx
    manage_explorer.json_response = lambda data, **_kwargs: data
    manage_explorer._gateway = MagicMock()
    manage_explorer.push_worker_config = MagicMock(return_value=True)
    # No cross-service lookup in unit tests: report the base URL as unconfigured.
    manage_explorer.base_url_configured = lambda: False
    manage_explorer.repository.get_connector.return_value = {
        "connector_id": CONNECTOR,
        "config": dict(_SETTINGS),
    }
    yield


def _qs(params: dict):
    return lambda name, default=None: params.get(name, default)


class TestBrowse:
    def test_lists_folders_and_objects(self):
        manage_explorer.app.current_event.get_query_string_value = _qs({"prefix": "media/"})
        manage_explorer._gateway.list_objects.return_value = {
            "CommonPrefixes": [{"Prefix": "media/videos/"}],
            "Contents": [{"Key": "media/a.mp4", "Size": 10, "StorageClass": "STANDARD"}],
            "IsTruncated": False,
        }
        result = manage_explorer.browse_objects(CONNECTOR)
        assert result["prefix"] == "media/"
        assert result["folders"][0]["name"] == "videos"
        assert result["objects"][0]["name"] == "a.mp4"

    def test_invalid_prefix_is_400(self):
        manage_explorer.app.current_event.get_query_string_value = _qs({"prefix": "/bad"})
        with pytest.raises(manage_explorer.BadRequestError):
            manage_explorer.browse_objects(CONNECTOR)

    def test_search_filters_objects(self):
        manage_explorer.app.current_event.get_query_string_value = _qs(
            {"prefix": "media/", "search": "clip"}
        )
        manage_explorer._gateway.list_objects.return_value = {
            "Contents": [
                {"Key": "media/clip.mp4", "Size": 1},
                {"Key": "media/other.mov", "Size": 1},
            ],
            "CommonPrefixes": [],
            "IsTruncated": False,
        }
        result = manage_explorer.browse_objects(CONNECTOR)
        assert len(result["objects"]) == 1
        assert result["objects"][0]["key"] == "media/clip.mp4"

    def test_missing_connector_is_404(self):
        manage_explorer.repository.get_connector.return_value = None
        manage_explorer.app.current_event.get_query_string_value = _qs({"prefix": ""})
        with pytest.raises(manage_explorer.NotFoundError):
            manage_explorer.browse_objects(CONNECTOR)


class TestRegistrationStatus:
    def test_prefix_excluded(self):
        manage_explorer.repository.get_connector.return_value = {
            "connector_id": CONNECTOR,
            "config": {**_SETTINGS, "prefixFilter": {"include": ["images/"], "exclude": []}},
        }
        manage_explorer.repository.list_human_review_events.return_value = []
        manage_explorer.app.current_event.get_query_string_value = _qs(
            {"storageUri": "s3://media-bucket/videos/x.mp4"}
        )
        result = manage_explorer.get_registration_status(CONNECTOR)
        assert result["status"] == "prefix_excluded"

    def test_failed_from_human_review(self):
        manage_explorer.repository.list_human_review_events.return_value = [
            {
                "storage_uri": "s3://media-bucket/videos/x.mp4",
                "error_code": "ACCESS_DENIED",
                "failure_class": "delivery",
            }
        ]
        manage_explorer.app.current_event.get_query_string_value = _qs(
            {"storageUri": "s3://media-bucket/videos/x.mp4"}
        )
        result = manage_explorer.get_registration_status(CONNECTOR)
        assert result["status"] == "failed"
        assert result["errorCode"] == "ACCESS_DENIED"

    def test_pending_when_no_signal(self):
        manage_explorer.repository.list_human_review_events.return_value = []
        manage_explorer.app.current_event.get_query_string_value = _qs(
            {"storageUri": "s3://media-bucket/videos/x.mp4"}
        )
        result = manage_explorer.get_registration_status(CONNECTOR)
        assert result["status"] == "pending"

    def test_missing_storage_uri_is_400(self):
        manage_explorer.app.current_event.get_query_string_value = _qs({})
        with pytest.raises(manage_explorer.BadRequestError):
            manage_explorer.get_registration_status(CONNECTOR)


class TestManagePrefix:
    def test_add_a_pattern_to_the_include_list(self):
        manage_explorer.repository.update_connector.return_value = {"connector_id": CONNECTOR}
        manage_explorer.parse_request_body = lambda app, model: SimpleNamespace(
            action="add", prefix="raw/2026/", list="include"
        )
        result = manage_explorer.manage_prefix(CONNECTOR)
        assert result["prefixFilter"] == {"include": ["raw/2026/"], "exclude": []}
        # The worker gets the change first, then the record, with ConnectorUpdated
        # recorded in the same write (the outbox) and published after it.
        pushed = manage_explorer.push_worker_config.call_args.args[1]
        assert pushed["prefixFilter"]["include"] == ["raw/2026/"]
        call = manage_explorer.repository.update_connector.call_args
        assert call.args[2] == {"config": pushed}
        assert call.kwargs["record_events"] is not None
        manage_explorer.connector_outbox.publish.assert_called_once()

    def test_remove_a_pattern_from_the_exclude_list(self):
        manage_explorer.repository.get_connector.return_value = {
            "connector_id": CONNECTOR,
            "config": {**_SETTINGS, "prefixFilter": {"include": [], "exclude": ["tmp/"]}},
        }
        manage_explorer.parse_request_body = lambda app, model: SimpleNamespace(
            action="remove", prefix="tmp/", list="exclude"
        )
        result = manage_explorer.manage_prefix(CONNECTOR)
        assert result["prefixFilter"]["exclude"] == []

    def test_a_change_the_worker_cannot_take_is_not_recorded(self):
        manage_explorer.push_worker_config.side_effect = RuntimeError("throttled")
        manage_explorer.error_response = lambda status, code, message, **_: (status, code)
        manage_explorer.parse_request_body = lambda app, model: SimpleNamespace(
            action="add", prefix="raw/", list="include"
        )
        assert manage_explorer.manage_prefix(CONNECTOR) == (502, "WORKER_UPDATE_FAILED")
        manage_explorer.repository.update_connector.assert_not_called()

    def test_a_change_too_large_for_the_workers_environment_is_a_settings_refusal(self):
        manage_explorer.push_worker_config.side_effect = manage_explorer.ConfigInvalid(
            [{"path": "", "message": "the worker's environment would be 4200 bytes"}]
        )
        manage_explorer.error_response = lambda status, code, message, **_: (status, code)
        manage_explorer.parse_request_body = lambda app, model: SimpleNamespace(
            action="add", prefix="raw/", list="include"
        )
        assert manage_explorer.manage_prefix(CONNECTOR) == (400, "INVALID_CONFIG")
        manage_explorer.repository.update_connector.assert_not_called()

    def test_invalid_prefix_is_400(self):
        manage_explorer.parse_request_body = lambda app, model: SimpleNamespace(
            action="add", prefix="/bad", list="include"
        )
        with pytest.raises(manage_explorer.BadRequestError):
            manage_explorer.manage_prefix(CONNECTOR)


class TestCreateFolder:
    def test_creates_folder(self):
        manage_explorer.parse_request_body = lambda app, model: SimpleNamespace(prefix="media/new")
        result = manage_explorer.create_folder(CONNECTOR)
        assert result["created"] is True
        assert result["prefix"] == "media/new/"
        manage_explorer._gateway.create_folder.assert_called_once()

    def test_invalid_folder_is_400(self):
        manage_explorer.parse_request_body = lambda app, model: SimpleNamespace(prefix="../etc")
        with pytest.raises(manage_explorer.BadRequestError):
            manage_explorer.create_folder(CONNECTOR)


# --- storage-root snapshot routes ----------------------------------------------------
# The routes once camelCased the event detail (``connectorId``), which the assets
# projection rejects: it reads the snake_case keys every lifecycle event carries.


class TestStorageRootSnapshotRoutes:
    @pytest.fixture
    def routes(self, monkeypatch):
        import connectors.domain.lifecycle_events as _c_lifecycle

        monkeypatch.setitem(sys.modules, "domain.lifecycle_events", _c_lifecycle)
        import importlib

        import connectors.api.routes.storage_roots as mod

        mod = importlib.reload(mod)
        captured: dict = {}

        def _json(data, **kwargs):
            captured.update(data=data, kwargs=kwargs)
            return data

        def _paginated(**kwargs):
            captured.update(data=kwargs.get("items"), kwargs=kwargs)
            return kwargs

        monkeypatch.setattr(mod, "json_response", _json)
        monkeypatch.setattr(mod, "paginated_response", _paginated)
        monkeypatch.setattr(mod, "get_current_context", _ctx)
        record = {
            "SK": "INFO",
            "connector_id": CONNECTOR,
            "tenant_id": TENANT,
            "config_rev": 3,
            "connector_type": "s3",
            "name": "intake",
            "status": "active",
            "bucket_name": "uploads",
            "bucket_region": "us-east-1",
        }
        repo = MagicMock()
        repo.get_connector.return_value = record
        repo.list_connectors.return_value = ([record], None)
        monkeypatch.setattr(mod, "repository", repo)
        return mod, captured

    def test_one_snapshot_keeps_the_event_detail_snake_case(self, routes):
        mod, captured = routes
        mod.get_storage_root(CONNECTOR)
        assert captured["kwargs"].get("convert_case") is False
        assert captured["data"]["detail"]["connector_id"] == CONNECTOR
        assert captured["data"]["detail"]["config_rev"] == 3

    def test_the_list_keeps_the_event_detail_snake_case(self, routes):
        mod, captured = routes
        mod.list_storage_roots()
        assert captured["kwargs"].get("convert_case") is False
        assert captured["data"][0]["detail"]["tenant_id"] == TENANT

    def test_another_tenants_connector_is_not_found(self, routes):
        mod, _ = routes
        mod.repository.get_connector.return_value = {
            "connector_id": CONNECTOR,
            "tenant_id": "other",
        }
        with pytest.raises(mod.NotFoundError):
            mod.get_storage_root(CONNECTOR)

    def test_the_copiers_of_a_connector_are_listed_with_their_paths(self, routes):
        mod, captured = routes
        mod.repository.copy_targets_registered.return_value = (
            {"box-2": "in/b/", "box-1": "in/a/"},
            2,
        )
        mod.get_copy_targets(CONNECTOR)
        assert captured["data"] == {
            "connectorId": CONNECTOR,
            "copiers": [
                {"connectorId": "box-1", "prefix": "in/a/"},
                {"connectorId": "box-2", "prefix": "in/b/"},
            ],
        }
        mod.repository.copy_targets_registered.assert_called_once_with(TENANT, CONNECTOR)

    def test_the_copiers_of_another_tenants_connector_are_not_found(self, routes):
        mod, _ = routes
        mod.repository.get_connector.return_value = {"connector_id": CONNECTOR, "tenant_id": "x"}
        with pytest.raises(mod.NotFoundError):
            mod.get_copy_targets(CONNECTOR)
        mod.repository.copy_targets_registered.assert_not_called()

    def test_a_record_from_before_revisions_is_snapshotted_at_revision_1(self, routes):
        # Connectors that predated config_rev: the snapshot said 0, the
        # assets projection refused it, and every upload was deferred ROOT_NOT_ACCEPTING.
        mod, captured = routes
        legacy = dict(mod.repository.get_connector.return_value)
        legacy.pop("config_rev")
        mod.repository.get_connector.return_value = legacy
        mod.get_storage_root(CONNECTOR)
        assert captured["data"]["detail"]["config_rev"] == 1
