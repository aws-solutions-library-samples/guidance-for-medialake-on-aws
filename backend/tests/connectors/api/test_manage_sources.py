"""The sources API: watch, list, unwatch, browse and read a connector's sources.

The real route module over a mock repository and a stubbed worker dispatch; the
declarations are the shipped templates (TAMS 1.0.0 declares ``sources`` and
``read_range``, S3 4.0.0 neither).
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests._support.connector_templates import template

_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"
_CONNECTORS_ROOT = _BACKEND_SRC / "connectors"
_CONNECTORS_API = _CONNECTORS_ROOT / "api"

SOURCE_ID = "0b9a6c1e-5d4f-4c33-9a3e-8a1f2b3c4d5e"
CONNECTOR = {
    "connector_id": "c1",
    "tenant_id": "t1",
    "connector_type": "tams",
    "status": "active",
    "deployed_version": "tams#1.0.0",
    "lambda_function_name": "ml-dev-connector-c1-poll",
    "config": {"integrationId": "int-1", "completeAfterSeconds": 3600},
}


class _Event:
    def __init__(self) -> None:
        self.body: str | None = None
        self.query: dict[str, str] = {}

    @property
    def json_body(self):
        return json.loads(self.body) if self.body else None

    def get_query_string_value(self, name, default_value=None):
        return self.query.get(name, default_value)


class _FakeApp:
    def __init__(self) -> None:
        self.current_event = _Event()

    @staticmethod
    def _route(_path):
        return lambda function: function

    get = put = post = delete = patch = _route


class _Ctx(SimpleNamespace):
    def has_permission(self, permission: str) -> bool:
        return permission in self.permissions


@pytest.fixture
def api(monkeypatch):
    for path in (str(_CONNECTORS_API), str(_CONNECTORS_ROOT)):
        monkeypatch.syspath_prepend(path)
    from connectors.domain import declaration, sources
    from connectors.infra import worker_dispatch

    for name, module in {
        "domain": sys.modules["connectors.domain"],
        "domain.declaration": declaration,
        "domain.sources": sources,
        "infra": sys.modules["connectors.infra"],
        "infra.worker_dispatch": worker_dispatch,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    declarations = {
        "tams": declaration.declaration_of(plain_source_template()),
        "tams-cuts": declaration.declaration_of(cut_sources_template()),
        "tams-events": declaration.declaration_of(template("tams", "1.0.0")),
        "s3": declaration.declaration_of(template("s3", "1.0.0")),
        "box": declaration.declaration_of(template("box", "2.0.0")),
    }
    repository = MagicMock()
    repository.get_connector.return_value = dict(CONNECTOR)
    repository.list_sources.return_value = []
    repository.get_source.return_value = {
        "SK": f"SOURCE#{SOURCE_ID}",
        "source_ref": SOURCE_ID,
        "status": "watching",
    }
    repository.watch_source.side_effect = lambda tenant, cid, ref, *, label, added_by, config: {
        "source_ref": ref,
        "status": "watching",
        "added_by": added_by,
        **({"label": label} if label else {}),
        **({"config": config} if config is not None else {}),
    }
    handler = ModuleType("handler")
    handler.app = _FakeApp()
    handler.logger = MagicMock()
    handler.metrics = MagicMock()
    handler.repository = repository
    handler.tracer = SimpleNamespace(capture_method=lambda function: function)
    handler.declaration_for = lambda item: declarations[item["connector_type"]]
    monkeypatch.setitem(sys.modules, "handler", handler)

    monkeypatch.delitem(sys.modules, "connectors.api.routes.manage_sources", raising=False)
    module = importlib.import_module("connectors.api.routes.manage_sources")
    ctx = _Ctx(tenant_id="t1", user_id="u1", is_service=False, permissions=set())
    monkeypatch.setattr(module, "get_current_context", lambda: ctx)
    invoke = MagicMock(return_value=None)
    monkeypatch.setattr(module, "invoke_worker", invoke)
    return SimpleNamespace(
        module=module,
        repository=repository,
        event=handler.app.current_event,
        ctx=ctx,
        invoke=invoke,
    )


def plain_source_template() -> dict:
    """The shipped live-source template without the capabilities that publish events or
    create sources for derived assets, for a connector that does neither."""
    shipped = template("tams", "1.0.0")
    return {
        **shipped,
        "capabilities": [c for c in shipped["capabilities"] if c != "publish_events"],
    }


def cut_sources_template() -> dict:
    """A live-source template that also creates sources for its derived assets."""
    plain = plain_source_template()
    return {**plain, "capabilities": [*plain["capabilities"], "create_derived_asset_sources"]}


def _json(response) -> dict:
    return json.loads(response.body)


def _as_s3(api) -> None:
    api.repository.get_connector.return_value = {
        **CONNECTOR,
        "connector_type": "s3",
        "deployed_version": "s3#1.0.0",
    }


def _as_media_service(api) -> None:
    api.ctx.is_service = True
    api.ctx.permissions = {"connectors.sources:read-range"}


# --------------------------------------------------------------------------- #
# GET /connectors/{id}/sources
# --------------------------------------------------------------------------- #


class TestList:
    def test_each_watched_source_with_its_state(self, api) -> None:
        api.repository.list_sources.return_value = [
            (
                {"source_ref": SOURCE_ID, "label": "Studio", "status": "watching"},
                {"asset_id": "a1", "head": "100", "end": "100", "observed_at": "2026-01-01T00:00Z"},
            ),
            ({"source_ref": "other", "status": "watching"}, None),
        ]

        response = api.module.list_sources("c1")

        assert response.status_code == 200
        items = _json(response)["data"]["items"]
        assert items[0]["sourceRef"] == SOURCE_ID
        assert items[0]["assetId"] == "a1"
        assert items[0]["liveness"] == "complete"
        assert items[0]["head"] == "100"
        assert items[1] == {"sourceRef": "other", "status": "watching"}
        api.repository.list_sources.assert_called_once_with("t1", "c1")

    def test_a_connector_without_sources_is_refused(self, api) -> None:
        _as_s3(api)
        response = api.module.list_sources("c1")
        assert response.status_code == 409
        assert _json(response)["error"]["code"] == "CAPABILITY_NOT_DECLARED"
        api.repository.list_sources.assert_not_called()

    def test_a_missing_or_deleted_connector_is_not_found(self, api) -> None:
        from shared_utilities.exceptions import NotFoundError

        api.repository.get_connector.return_value = None
        with pytest.raises(NotFoundError):
            api.module.list_sources("c1")
        api.repository.get_connector.return_value = {**CONNECTOR, "status": "deleted"}
        with pytest.raises(NotFoundError):
            api.module.list_sources("c1")


# --------------------------------------------------------------------------- #
# PUT / DELETE /connectors/{id}/sources/{sourceRef}
# --------------------------------------------------------------------------- #


class TestWatch:
    def test_the_row_is_written_lower_case_then_observed(self, api) -> None:
        api.event.body = json.dumps({"label": "  Studio 1 "})

        response = api.module.watch_source("c1", SOURCE_ID.upper())

        assert response.status_code == 200
        assert _json(response)["data"] == {
            "sourceRef": SOURCE_ID,
            "label": "Studio 1",
            "status": "watching",
            "addedBy": "u1",
        }
        api.repository.watch_source.assert_called_once_with(
            "t1", "c1", SOURCE_ID, label="Studio 1", config=None, added_by="u1"
        )
        api.invoke.assert_called_once()
        args, kwargs = api.invoke.call_args
        assert args[1:] == ("observe", {"sourceRef": SOURCE_ID})
        assert kwargs == {"asynchronous": True}

    def test_a_first_watch_applies_the_declared_source_defaults(self, api) -> None:
        api.repository.get_source.return_value = None

        response = api.module.watch_source("c1", SOURCE_ID)

        assert response.status_code == 200
        assert api.repository.watch_source.call_args.kwargs["config"] == {
            "derivationMethod": "none",
            "derivationEverySeconds": 3600,
            "derivationAnchorSeconds": 0,
            "windowSeconds": 60,
        }

    def test_a_watch_with_settings_validates_them_against_the_declaration(self, api) -> None:
        api.event.body = json.dumps(
            {"config": {"derivationMethod": "interval", "derivationEverySeconds": 1800}}
        )

        response = api.module.watch_source("c1", SOURCE_ID)

        assert response.status_code == 200, response.body
        stored = api.repository.watch_source.call_args.kwargs["config"]
        assert stored["derivationMethod"] == "interval"
        assert stored["derivationEverySeconds"] == 1800
        assert stored["windowSeconds"] == 60  # a default the request did not name
        assert _json(response)["data"]["config"] == stored

    def test_settings_the_declaration_refuses_are_a_400_naming_the_field(self, api) -> None:
        api.event.body = json.dumps({"config": {"derivationEverySeconds": 5}})

        response = api.module.watch_source("c1", SOURCE_ID)

        assert response.status_code == 400
        error = _json(response)["error"]
        assert error["code"] == "INVALID_CONFIG"
        assert error["details"][0]["field"] == "derivationEverySeconds"
        api.repository.watch_source.assert_not_called()

    def test_a_re_watch_without_settings_keeps_the_stored_ones(self, api) -> None:
        api.event.body = json.dumps({"label": "x"})
        response = api.module.watch_source("c1", SOURCE_ID)
        assert response.status_code == 200
        assert api.repository.watch_source.call_args.kwargs["config"] is None

    def test_an_empty_body_watches_without_a_label(self, api) -> None:
        response = api.module.watch_source("c1", SOURCE_ID)
        assert response.status_code == 200
        assert api.repository.watch_source.call_args.kwargs["label"] is None

    def test_a_connector_creating_derived_sources_is_asked_first(self, api) -> None:
        api.repository.get_connector.return_value = {**CONNECTOR, "connector_type": "tams-cuts"}

        response = api.module.watch_source("c1", SOURCE_ID)

        assert response.status_code == 200, response.body
        (check, observe) = api.invoke.call_args_list
        assert check.args[1:] == ("check_watchable", {"sourceRef": SOURCE_ID})
        assert check.kwargs == {}
        assert observe.args[1] == "observe"

    def test_the_workers_refusal_of_its_own_deployments_source_is_passed_through(self, api) -> None:
        from connectors.infra.worker_dispatch import WorkerCallFailed

        api.repository.get_connector.return_value = {**CONNECTOR, "connector_type": "tams-cuts"}
        api.invoke.side_effect = WorkerCallFailed(
            409, "SOURCE_CREATED_BY_MEDIA_LAKE", "This source is a Media Lake cut"
        )

        response = api.module.watch_source("c1", SOURCE_ID)

        assert response.status_code == 409
        assert _json(response)["error"]["code"] == "SOURCE_CREATED_BY_MEDIA_LAKE"
        api.repository.watch_source.assert_not_called()

    def test_an_unanswered_watch_check_does_not_refuse_the_watch(self, api) -> None:
        from connectors.infra.worker_dispatch import WorkerCallFailed

        api.repository.get_connector.return_value = {**CONNECTOR, "connector_type": "tams-cuts"}
        api.invoke.side_effect = [WorkerCallFailed(504, "WORKER_TIMEOUT", "slow"), None]

        response = api.module.watch_source("c1", SOURCE_ID)

        assert response.status_code == 200
        api.repository.watch_source.assert_called_once()

    def test_a_connector_without_the_capability_is_not_asked(self, api) -> None:
        api.module.watch_source("c1", SOURCE_ID)
        assert [c.args[1] for c in api.invoke.call_args_list] == ["observe"]

    def test_a_failed_observe_nudge_is_not_a_failed_watch(self, api) -> None:
        from connectors.infra.worker_dispatch import WorkerCallFailed

        api.invoke.side_effect = WorkerCallFailed(409, "CONNECTOR_NOT_PROVISIONED", "later")
        response = api.module.watch_source("c1", SOURCE_ID)
        assert response.status_code == 200

    @pytest.mark.parametrize(
        ("ref", "body"),
        [
            ("a%2Fb", None),
            ("x" * 129, None),
            (SOURCE_ID, json.dumps({"label": 5})),
            (SOURCE_ID, json.dumps({"label": "x" * 257})),
            (SOURCE_ID, json.dumps({"colour": "red"})),
            (SOURCE_ID, json.dumps(["label"])),
            (SOURCE_ID, "{not json"),
        ],
    )
    def test_invalid_input_is_refused_before_anything_is_written(self, api, ref, body) -> None:
        api.event.body = body
        response = api.module.watch_source("c1", ref)
        assert response.status_code == 400
        assert _json(response)["error"]["code"] == "VALIDATION_ERROR"
        api.repository.watch_source.assert_not_called()
        api.invoke.assert_not_called()

    def test_a_connector_without_sources_is_refused(self, api) -> None:
        _as_s3(api)
        response = api.module.watch_source("c1", SOURCE_ID)
        assert response.status_code == 409
        api.repository.watch_source.assert_not_called()


class TestUnwatch:
    def test_unwatching_is_idempotent(self, api) -> None:
        api.repository.unwatch_source.return_value = False
        response = api.module.unwatch_source("c1", SOURCE_ID.upper())
        assert response.status_code == 204
        api.repository.unwatch_source.assert_called_once_with("t1", "c1", SOURCE_ID)
        api.invoke.assert_not_called()

    def test_unwatching_asks_the_worker_to_release_the_source(self, api) -> None:
        api.repository.unwatch_source.return_value = True
        response = api.module.unwatch_source("c1", SOURCE_ID)
        assert response.status_code == 204
        api.invoke.assert_called_once()
        args, kwargs = api.invoke.call_args
        assert args[1:] == ("release", {"sourceRef": SOURCE_ID})
        assert kwargs == {"asynchronous": True}

    def test_a_failed_release_nudge_is_not_a_failed_unwatch(self, api) -> None:
        from connectors.infra.worker_dispatch import WorkerCallFailed

        api.repository.unwatch_source.return_value = True
        api.invoke.side_effect = WorkerCallFailed(409, "CONNECTOR_NOT_PROVISIONED", "gone")
        assert api.module.unwatch_source("c1", SOURCE_ID).status_code == 204

    def test_a_connector_without_sources_is_refused(self, api) -> None:
        _as_s3(api)
        assert api.module.unwatch_source("c1", SOURCE_ID).status_code == 409


# --------------------------------------------------------------------------- #
# GET /connectors/{id}/sources/available
# --------------------------------------------------------------------------- #


class TestAvailable:
    def test_q_cursor_and_limit_reach_the_worker(self, api) -> None:
        api.event.query = {"q": " studio ", "cursor": "abc", "limit": "20"}
        api.invoke.return_value = {
            "items": [{"sourceRef": SOURCE_ID.upper(), "label": "Studio", "live": True}],
            "nextCursor": "def",
        }

        response = api.module.list_available_sources("c1")

        assert response.status_code == 200
        assert _json(response)["data"] == {
            "items": [{"sourceRef": SOURCE_ID, "label": "Studio", "live": True}],
            "nextCursor": "def",
        }
        args, kwargs = api.invoke.call_args
        assert args[1:] == (
            "list_available_sources",
            {"limit": 20, "query": "studio", "cursor": "abc"},
        )
        assert kwargs == {}

    def test_the_default_limit_is_fifty_and_the_last_page_has_no_cursor(self, api) -> None:
        api.invoke.return_value = {"items": []}
        response = api.module.list_available_sources("c1")
        assert _json(response)["data"] == {"items": [], "nextCursor": None}
        assert api.invoke.call_args.args[2] == {"limit": 50}

    @pytest.mark.parametrize("limit", ["0", "101", "ten"])
    def test_a_limit_out_of_range_is_refused(self, api, limit) -> None:
        api.event.query = {"limit": limit}
        response = api.module.list_available_sources("c1")
        assert response.status_code == 400
        api.invoke.assert_not_called()

    def test_a_worker_refusal_passes_through(self, api) -> None:
        from connectors.infra.worker_dispatch import WorkerCallFailed

        api.invoke.side_effect = WorkerCallFailed(502, "STORE_UNAVAILABLE", "store down")
        response = api.module.list_available_sources("c1")
        assert response.status_code == 502
        assert _json(response)["error"] == {"code": "STORE_UNAVAILABLE", "message": "store down"}

    def test_a_result_without_items_is_a_502(self, api) -> None:
        api.invoke.return_value = {"sources": []}
        response = api.module.list_available_sources("c1")
        assert response.status_code == 502
        assert _json(response)["error"]["code"] == "WORKER_RESPONSE_INVALID"


# --------------------------------------------------------------------------- #
# POST /connectors/{id}/sources/{sourceRef}/read
# --------------------------------------------------------------------------- #

READ_RESULT = {
    "window": "live",
    "sourceState": "growing",
    "edge": "200",
    "frame": {"start": "100", "end": "200"},
    "tracks": [
        {
            "trackId": "main",
            "role": "muxed",
            "topologyId": "flow-1",
            "segmentDuration": 6.0,
            "segments": [
                {"id": "o1", "start": "100", "end": "200", "url": "https://s", "initUrl": None}
            ],
        }
    ],
    "warnings": [],
}


class TestRead:
    def test_the_worker_s_read_result_is_served_verbatim(self, api) -> None:
        _as_media_service(api)
        api.event.body = json.dumps({"window": {"kind": "live", "maxSegments": 900}})
        api.invoke.return_value = READ_RESULT

        response = api.module.read_source_range("c1", SOURCE_ID)

        assert response.status_code == 200
        assert _json(response)["data"] == READ_RESULT
        args, kwargs = api.invoke.call_args
        assert args[1:] == (
            "read_range",
            {"sourceRef": SOURCE_ID, "window": {"kind": "live", "maxSegments": 900}},
        )
        assert kwargs == {}

    def test_tracks_are_passed_on(self, api) -> None:
        _as_media_service(api)
        api.event.body = json.dumps(
            {"window": {"kind": "range", "start": "1", "end": "2"}, "tracks": ["video"]}
        )
        api.invoke.return_value = READ_RESULT
        api.module.read_source_range("c1", SOURCE_ID)
        assert api.invoke.call_args.args[2]["tracks"] == ["video"]

    @pytest.mark.parametrize(
        ("is_service", "permissions"),
        [
            (False, {"connectors.sources:read-range"}),
            (True, set()),
            (True, {"connectors:update"}),
        ],
    )
    def test_only_a_service_holding_the_capability_reads(
        self, api, is_service, permissions
    ) -> None:
        api.ctx.is_service = is_service
        api.ctx.permissions = permissions
        api.event.body = json.dumps({"window": {"kind": "live"}})
        response = api.module.read_source_range("c1", SOURCE_ID)
        assert response.status_code == 403
        api.invoke.assert_not_called()

    def test_an_unwatched_source_is_not_read(self, api) -> None:
        _as_media_service(api)
        api.event.body = json.dumps({"window": {"kind": "live"}})
        api.repository.get_source.return_value = None
        api.repository.get_source_state.return_value = None
        response = api.module.read_source_range("c1", SOURCE_ID)
        assert response.status_code == 404
        assert _json(response)["error"]["code"] == "SOURCE_NOT_WATCHED"
        api.invoke.assert_not_called()

    def test_an_unwatched_source_whose_asset_the_connector_holds_is_read(self, api) -> None:
        """Unwatching completes the asset; it still plays on demand."""
        _as_media_service(api)
        api.event.body = json.dumps({"window": {"kind": "live"}})
        api.repository.get_source.return_value = None
        api.repository.get_source_state.return_value = {"asset_id": "asset-1"}
        api.invoke.return_value = {"window": "live", "tracks": []}
        response = api.module.read_source_range("c1", SOURCE_ID)
        assert response.status_code == 200
        api.repository.get_source_state.assert_called_once_with("t1", "c1", SOURCE_ID)
        assert api.invoke.call_args.args[1] == "read_range"

    def test_a_never_observed_unwatched_source_is_not_read(self, api) -> None:
        _as_media_service(api)
        api.event.body = json.dumps({"window": {"kind": "live"}})
        api.repository.get_source.return_value = None
        api.repository.get_source_state.return_value = {"asset_id": None}
        assert api.module.read_source_range("c1", SOURCE_ID).status_code == 404

    def test_a_connector_without_read_range_is_refused(self, api) -> None:
        _as_media_service(api)
        api.event.body = json.dumps({"window": {"kind": "live"}})
        _as_s3(api)
        response = api.module.read_source_range("c1", SOURCE_ID)
        assert response.status_code == 409
        assert _json(response)["error"]["code"] == "CAPABILITY_NOT_DECLARED"

    @pytest.mark.parametrize(
        "body",
        [
            None,
            {"window": {"kind": "vod"}},
            {"window": "live"},
            {"window": {"kind": "live"}, "tracks": "video"},
            {"window": {"kind": "live"}, "extra": 1},
        ],
    )
    def test_a_malformed_read_is_refused(self, api, body) -> None:
        _as_media_service(api)
        api.event.body = json.dumps(body) if body is not None else None
        response = api.module.read_source_range("c1", SOURCE_ID)
        assert response.status_code == 400
        api.invoke.assert_not_called()

    @pytest.mark.parametrize(
        ("status", "code"),
        [(404, "MEDIA_UNAVAILABLE"), (409, "WAITING_FOR_TAMS_MEDIA"), (504, "STORE_UNAVAILABLE")],
    )
    def test_a_worker_refusal_keeps_its_status_and_code(self, api, status, code) -> None:
        from connectors.infra.worker_dispatch import WorkerCallFailed

        _as_media_service(api)
        api.event.body = json.dumps({"window": {"kind": "live"}})
        api.invoke.side_effect = WorkerCallFailed(status, code, "why")
        response = api.module.read_source_range("c1", SOURCE_ID)
        assert response.status_code == status
        assert _json(response)["error"] == {"code": code, "message": "why"}


# --------------------------------------------------------------------------- #
# PUT /connectors/{id}/sources/{ref}/scope and POST .../republish (TAMS 1.0.0)
# --------------------------------------------------------------------------- #

PLAYING = "087bd52b-0000-4000-8000-000000000002"
MEMBER = "86430d89-0000-4000-8000-000000000005"
MEMBER_SOURCE = "482b43f7-0000-4000-8000-000000000009"


def _as_live_source_node(api) -> None:
    api.ctx.is_service = True
    api.ctx.permissions = {"connectors.source-scope:write"}


def _as_tams_2_4(api) -> None:
    api.repository.get_connector.return_value = {
        **CONNECTOR,
        "connector_type": "tams-events",
        "deployed_version": "tams#1.0.0",
    }


def _scope(**changes) -> dict:
    return {
        "source_ids": [SOURCE_ID, MEMBER_SOURCE],
        "flow_ids": [PLAYING, MEMBER],
        "playing_external_id": PLAYING,
        "playing_flow_ids": [PLAYING],
        **changes,
    }


class TestScope:
    def test_a_live_source_node_stores_the_scope_on_the_state_row(self, api) -> None:
        _as_live_source_node(api)
        api.event.body = json.dumps(_scope(flow_ids=[PLAYING.upper(), MEMBER]))

        response = api.module.put_source_scope("c1", SOURCE_ID)

        assert response.status_code == 200
        assert _json(response)["data"] == {"sourceRef": SOURCE_ID, "playingExternalId": PLAYING}
        api.repository.put_source_scope.assert_called_once_with(
            "t1",
            "c1",
            SOURCE_ID,
            source_ids=[SOURCE_ID, MEMBER_SOURCE],
            flow_ids=[PLAYING, MEMBER],
            playing_external_id=PLAYING,
            playing_flow_ids=[PLAYING],
        )

    @pytest.mark.parametrize(
        ("is_service", "permissions"),
        [(False, {"connectors.source-scope:write"}), (True, set()), (True, {"connectors:update"})],
    )
    def test_only_a_service_holding_the_capability_reports(
        self, api, is_service, permissions
    ) -> None:
        api.ctx.is_service = is_service
        api.ctx.permissions = permissions
        api.event.body = json.dumps(_scope())
        assert api.module.put_source_scope("c1", SOURCE_ID).status_code == 403
        api.repository.put_source_scope.assert_not_called()

    @pytest.mark.parametrize(
        "body",
        [
            _scope(playing_flow_ids=[MEMBER_SOURCE]),
            _scope(playing_flow_ids=[PLAYING, MEMBER, MEMBER]),
            _scope(playing_flow_ids=[]),
            _scope(playing_external_id=MEMBER_SOURCE),
            _scope(source_ids=[MEMBER_SOURCE]),
            _scope(flow_ids=["not-a-uuid"]),
            _scope(flow_ids=[PLAYING] * 33),
            {**_scope(), "extra": 1},
        ],
    )
    def test_a_scope_that_does_not_hold_together_is_refused(self, api, body) -> None:
        _as_live_source_node(api)
        api.event.body = json.dumps(body)
        response = api.module.put_source_scope("c1", SOURCE_ID)
        assert response.status_code == 400
        api.repository.put_source_scope.assert_not_called()

    def test_an_unwatched_source_is_not_found(self, api) -> None:
        _as_live_source_node(api)
        api.repository.get_source.return_value = None
        api.event.body = json.dumps(_scope())
        response = api.module.put_source_scope("c1", SOURCE_ID)
        assert response.status_code == 404
        assert _json(response)["error"]["code"] == "SOURCE_NOT_WATCHED"


class TestRepublish:
    def test_the_worker_publishes_from_since(self, api) -> None:
        _as_tams_2_4(api)
        api.invoke.return_value = {"sourceRef": SOURCE_ID, "head": "20", "since": "10"}
        api.event.body = json.dumps({"since": "10"})

        response = api.module.republish_source("c1", SOURCE_ID)

        assert response.status_code == 200
        (call,) = api.invoke.call_args_list
        assert call.args[1:] == ("republish", {"sourceRef": SOURCE_ID, "since": "10"})

    @pytest.mark.parametrize("body", [{}, {"since": 10}, {"since": "-1"}, {"since": "1", "x": 1}])
    def test_a_bad_since_is_refused(self, api, body) -> None:
        _as_tams_2_4(api)
        api.event.body = json.dumps(body)
        assert api.module.republish_source("c1", SOURCE_ID).status_code == 400
        api.invoke.assert_not_called()

    def test_a_version_that_publishes_no_events_is_refused(self, api) -> None:
        api.event.body = json.dumps({"since": "10"})
        response = api.module.republish_source("c1", SOURCE_ID)
        assert response.status_code == 409
        assert _json(response)["error"]["code"] == "CAPABILITY_NOT_DECLARED"

    def test_a_worker_refusal_passes_through(self, api) -> None:
        _as_tams_2_4(api)
        api.invoke.side_effect = api.module.WorkerCallFailed(409, "SOURCE_NOT_OBSERVED", "no")
        api.event.body = json.dumps({"since": "10"})
        response = api.module.republish_source("c1", SOURCE_ID)
        assert response.status_code == 409


def test_a_tams_2_4_watch_is_checked_first(api) -> None:
    _as_tams_2_4(api)
    api.event.body = json.dumps({})
    api.module.watch_source("c1", SOURCE_ID)
    assert [c.args[1] for c in api.invoke.call_args_list] == ["check_watchable", "observe"]
