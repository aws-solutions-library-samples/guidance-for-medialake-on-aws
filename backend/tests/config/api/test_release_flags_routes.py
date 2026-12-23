"""The three release flag routes, through the real resolver, models and response helpers.

``POST /config/ofrep/v1/evaluate/flags`` answers a raw OFREP body to every signed-in caller.
``GET`` and ``PATCH /config/release-flags`` are gated in the handler on
``platform.config:update``; a tenant admin holding ``*:*`` is refused.

Every test injects its own catalog by patching ``shared_utilities.release_flags.RELEASE_FLAGS``,
so the tests do not depend on the real catalog.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

# The route modules import their siblings flat (``from domain.events import ...``), as the
# Lambda unpacks them. ``domain`` lives in ``src/config``; put it first and drop any cached
# foreign ``domain`` so the bare imports resolve to the Config domain.
_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
if _config_src in sys.path:
    sys.path.remove(_config_src)
sys.path.insert(0, _config_src)
for _mod_name in list(sys.modules):
    if _mod_name == "domain" or _mod_name.startswith("domain."):
        del sys.modules[_mod_name]

from shared_utilities import release_flags  # noqa: E402
from shared_utilities.release_flags import ReleaseFlag  # noqa: E402
from shared_utilities.request_context import RequestContext  # noqa: E402

TABLE = "test-config-release-flag-routes"

_CATALOG = (
    ReleaseFlag("new-agents-ui", False, "raverrr", "2027-03-31", "The redesigned Agents screen."),
    ReleaseFlag("faster-search", True, "raverrr", "2027-04-30", "The faster search path."),
)

_PLATFORM = ["platform.config:update"]
_TENANT_ADMIN = ["*:*"]


def _event(method, path, *, body=None, headers=None):
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": headers or {},
        "multiValueHeaders": {},
        "queryStringParameters": None,
        "multiValueQueryStringParameters": None,
        "pathParameters": None,
        "stageVariables": None,
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {
            "resourcePath": path,
            "httpMethod": method,
            "requestId": "req-1",
            "stage": "v1",
            "identity": {"sourceIp": "127.0.0.1"},
        },
    }


_LAMBDA_CTX = SimpleNamespace(
    aws_request_id="req-1",
    function_name="test",
    memory_limit_in_mb=512,
    invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:test",
    get_remaining_time_in_millis=lambda: 30000,
)


@pytest.fixture
def api(monkeypatch):
    """The Config app with its release flag route on a moto table and a two-flag catalog."""
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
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
        import handler
        from repository import ConfigRepository
        from routes import release_flags as route
        from routes import system_settings

        repo = ConfigRepository(TABLE)
        monkeypatch.setattr(route, "repository", repo)
        monkeypatch.setattr(release_flags, "RELEASE_FLAGS", _CATALOG)
        events: list = []

        def accepted(event, **kw):
            """The bus took the event: ``publish_event`` answers its id."""
            events.append(event)
            return f"evt-{len(events)}"

        monkeypatch.setattr(route, "publish_event", accepted)
        state = {"permissions": _PLATFORM}

        def current_context():
            return RequestContext(tenant_id="t-1", user_id="u-1", permissions=state["permissions"])

        monkeypatch.setattr(system_settings, "get_current_context", current_context)
        yield SimpleNamespace(app=handler.app, repo=repo, events=events, state=state, route=route)


def _call(api, method, path, *, body=None, headers=None):
    resp = api.app.resolve(_event(method, path, body=body, headers=headers), _LAMBDA_CTX)
    parsed = json.loads(resp["body"]) if resp.get("body") else None
    return resp["statusCode"], parsed, resp


OFREP = "/config/ofrep/v1/evaluate/flags"
ADMIN = "/config/release-flags"


# ---------------------------------------------------------------------------
# 2.1  OFREP bulk evaluation
# ---------------------------------------------------------------------------


class TestOfrepEvaluate:
    def test_returns_the_raw_ofrep_body_without_the_envelope(self, api):
        status, body, _ = _call(api, "POST", OFREP, body={"context": {}})
        assert status == 200
        assert set(body) == {"flags"}  # no data/meta envelope
        assert [f["key"] for f in body["flags"]] == ["new-agents-ui", "faster-search"]
        first = body["flags"][0]
        assert first == {
            "key": "new-agents-ui",
            "value": False,
            "reason": "DEFAULT",
            "variant": "off",
            "metadata": {
                "default": False,
                "owner": "raverrr",
                "removeBy": "2027-03-31",
                "description": "The redesigned Agents screen.",
            },
        }

    def test_an_empty_body_and_a_missing_body_both_work(self, api):
        assert _call(api, "POST", OFREP)[0] == 200
        assert _call(api, "POST", OFREP, body={})[0] == 200

    def test_a_stored_value_wins_and_is_static(self, api):
        api.repo.update_release_flags("default", {"new-agents-ui": True}, actor="u-1")
        _, body, _ = _call(api, "POST", OFREP, body={})
        assert body["flags"][0]["value"] is True
        assert body["flags"][0]["reason"] == "STATIC"
        assert body["flags"][1]["reason"] == "DEFAULT"

    def test_the_context_is_ignored(self, api):
        _, plain, _ = _call(api, "POST", OFREP, body={})
        _, with_ctx, _ = _call(api, "POST", OFREP, body={"context": {"targetingKey": "someone"}})
        assert plain == with_ctx

    def test_headers_carry_an_etag_and_no_store(self, api):
        _, _, resp = _call(api, "POST", OFREP, body={})
        headers = {k.lower(): v for k, v in resp["multiValueHeaders"].items()}
        assert headers["cache-control"] == ["no-store"]
        assert len(headers["etag"]) == 1
        assert headers["etag"][0].startswith('"')

    def test_a_matching_if_none_match_gets_304_with_no_body(self, api):
        _, _, first = _call(api, "POST", OFREP, body={})
        etag = {k.lower(): v for k, v in first["multiValueHeaders"].items()}["etag"][0]
        status, body, resp = _call(api, "POST", OFREP, body={}, headers={"If-None-Match": etag})
        assert status == 304
        assert not resp.get("body")
        headers = {k.lower(): v for k, v in resp["multiValueHeaders"].items()}
        assert headers["etag"] == [etag]

    def test_if_none_match_is_matched_in_any_header_case_and_as_a_weak_or_listed_value(self, api):
        _, _, first = _call(api, "POST", OFREP, body={})
        etag = {k.lower(): v for k, v in first["multiValueHeaders"].items()}["etag"][0]
        for value in (f"W/{etag}", f'"other", {etag}', "*"):
            assert _call(api, "POST", OFREP, headers={"if-none-match": value})[0] == 304

    def test_a_stale_etag_gets_the_new_body_after_a_flip(self, api):
        _, _, first = _call(api, "POST", OFREP, body={})
        etag = {k.lower(): v for k, v in first["multiValueHeaders"].items()}["etag"][0]
        api.repo.update_release_flags("default", {"new-agents-ui": True}, actor="u-1")
        status, body, resp = _call(api, "POST", OFREP, body={}, headers={"If-None-Match": etag})
        assert status == 200
        assert body["flags"][0]["value"] is True
        new_etag = {k.lower(): v for k, v in resp["multiValueHeaders"].items()}["etag"][0]
        assert new_etag != etag

    def test_needs_no_platform_permission(self, api):
        api.state["permissions"] = []
        assert _call(api, "POST", OFREP, body={})[0] == 200

    def test_a_storage_failure_is_a_server_error_not_the_defaults(self, api, monkeypatch):
        def boom(tenant_id):
            raise RuntimeError("table down")

        monkeypatch.setattr(api.repo, "read_release_flags", boom)
        with pytest.raises(RuntimeError):
            _call(api, "POST", OFREP, body={})


# ---------------------------------------------------------------------------
# 2.2  Admin list
# ---------------------------------------------------------------------------


class TestAdminList:
    def test_platform_operator_gets_the_envelope(self, api):
        status, body, _ = _call(api, "GET", ADMIN)
        assert status == 200
        assert "data" in body and "meta" in body
        assert [f["key"] for f in body["data"]["flags"]] == ["new-agents-ui", "faster-search"]
        assert body["data"]["flags"][0]["metadata"]["removeBy"] == "2027-03-31"

    @pytest.mark.parametrize("permissions", [_TENANT_ADMIN, ["config:update"], ["config:*"], []])
    def test_anyone_else_gets_403(self, api, permissions):
        api.state["permissions"] = permissions
        status, _, _ = _call(api, "GET", ADMIN)
        assert status == 403


# ---------------------------------------------------------------------------
# 2.3  Admin write
# ---------------------------------------------------------------------------


class TestAdminPatch:
    def test_sets_a_flag_and_reads_it_back(self, api):
        status, body, _ = _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        assert status == 200
        flags = {f["key"]: f for f in body["data"]["flags"]}
        assert flags["new-agents-ui"]["value"] is True
        assert flags["new-agents-ui"]["reason"] == "STATIC"
        assert api.repo.read_release_flags("default") == {"new-agents-ui": True}

    def test_null_resets_to_the_catalog_default(self, api):
        _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        status, body, _ = _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": None}})
        assert status == 200
        assert body["data"]["flags"][0]["value"] is False
        assert body["data"]["flags"][0]["reason"] == "DEFAULT"
        assert api.repo.read_release_flags("default") == {}

    def test_an_unknown_key_is_400_and_nothing_is_written(self, api):
        status, _, _ = _call(
            api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True, "typo-flag": True}}
        )
        assert status == 400
        assert api.repo.read_release_flags("default") == {}
        assert api.events == []

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"flags": {}},
            {"flags": {"new-agents-ui": "true"}},
            {"flags": {"new-agents-ui": 1}},
            {"flags": ["new-agents-ui"]},
            {"flags": {"new-agents-ui": True}, "extra": 1},
            {"flags": None},
        ],
    )
    def test_a_malformed_body_is_400(self, api, body):
        status, _, _ = _call(api, "PATCH", ADMIN, body=body)
        assert status == 400
        assert api.repo.read_release_flags("default") == {}

    @pytest.mark.parametrize("permissions", [_TENANT_ADMIN, ["config:update"], []])
    def test_anyone_but_a_platform_operator_gets_403_and_nothing_is_written(self, api, permissions):
        api.state["permissions"] = permissions
        status, _, _ = _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        assert status == 403
        assert api.repo.read_release_flags("default") == {}
        assert api.events == []

    def test_the_actor_comes_from_the_request_context(self, api):
        _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        assert api.events[0].actor == "u-1"
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
        row = table.get_item(Key={"PK": "TENANT#default#SYSTEM_SETTINGS", "SK": "SETTINGS"})["Item"]
        assert row["updated_by"] == "u-1"

    def test_an_actor_in_the_body_is_refused(self, api):
        status, _, _ = _call(
            api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}, "actor": "evil"}
        )
        assert status == 400


class TestEvents:
    def test_one_event_per_changed_key(self, api):
        _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True, "faster-search": False}})
        assert len(api.events) == 2
        by_key = {e.key: e for e in api.events}
        ui = by_key["new-agents-ui"]
        assert (ui.old_value, ui.new_value) == (False, True)
        assert (ui.old_source, ui.new_source) == ("default", "stored")
        assert ui.actor == "u-1"
        assert ui.tenant_id == "default"
        assert ui.source == "media-lake.config"
        assert ui.detail_type == "ReleaseFlagChanged"
        search = by_key["faster-search"]
        assert (search.old_value, search.new_value) == (True, False)

    def test_reset_publishes_stored_to_default(self, api):
        _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        api.events.clear()
        _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": None}})
        (event,) = api.events
        assert (event.old_value, event.new_value) == (True, False)
        assert (event.old_source, event.new_source) == ("stored", "default")

    def test_a_no_op_publishes_nothing(self, api):
        _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        api.events.clear()
        _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})  # same value
        _call(api, "PATCH", ADMIN, body={"flags": {"faster-search": None}})  # never stored
        assert api.events == []

    def test_only_the_changed_keys_publish(self, api):
        _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        api.events.clear()
        _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True, "faster-search": False}})
        assert [e.key for e in api.events] == ["faster-search"]

    def test_a_stored_value_equal_to_the_default_is_a_change_of_source(self, api):
        _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": False}})
        (event,) = api.events
        assert (event.old_value, event.new_value) == (False, False)
        assert (event.old_source, event.new_source) == ("default", "stored")


class TestAFlipIsNeverLeftUnrecorded:
    """A flip with no record is worse than no flip: nobody can say who turned a feature on.

    ``publish_event`` answers ``None`` when the bus did not take the event and may raise. In
    both cases the flag goes back to what it was and the caller gets 503.
    """

    @staticmethod
    def _refuse(api, monkeypatch, *, keys=None, raises=False):
        """Make the bus refuse events (for ``keys`` only, when given). Returns the tries."""
        tried: list = []

        def publish(event, **kw):
            tried.append(event.key)
            if keys is not None and event.key not in keys:
                api.events.append(event)
                return "evt-ok"
            if raises:
                raise RuntimeError("bus down")
            return None

        monkeypatch.setattr(api.route, "publish_event", publish)
        return tried

    @pytest.mark.parametrize("raises", [False, True])
    def test_an_unrecorded_set_is_undone_and_answers_503(self, api, monkeypatch, raises):
        self._refuse(api, monkeypatch, raises=raises)
        status, body, _ = _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        assert status == 503
        assert "new-agents-ui" in json.dumps(body)
        assert api.repo.read_release_flags("default") == {}

    def test_an_unrecorded_reset_puts_the_stored_value_back(self, api, monkeypatch):
        _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        self._refuse(api, monkeypatch)
        status, _, _ = _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": None}})
        assert status == 503
        assert api.repo.read_release_flags("default") == {"new-agents-ui": True}

    def test_an_unrecorded_change_of_value_puts_the_old_value_back(self, api, monkeypatch):
        _call(api, "PATCH", ADMIN, body={"flags": {"faster-search": False}})
        self._refuse(api, monkeypatch)
        status, _, _ = _call(api, "PATCH", ADMIN, body={"flags": {"faster-search": True}})
        assert status == 503
        assert api.repo.read_release_flags("default") == {"faster-search": False}

    def test_only_the_unrecorded_flag_is_undone(self, api, monkeypatch):
        self._refuse(api, monkeypatch, keys={"faster-search"})
        status, body, _ = _call(
            api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True, "faster-search": False}}
        )
        assert status == 503
        text = json.dumps(body)
        assert "faster-search" in text and "new-agents-ui" not in text
        assert api.repo.read_release_flags("default") == {"new-agents-ui": True}
        assert [e.key for e in api.events] == ["new-agents-ui"]

    def test_the_record_is_tried_twice_before_the_flip_is_undone(self, api, monkeypatch):
        tried = self._refuse(api, monkeypatch)
        _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        assert tried == ["new-agents-ui", "new-agents-ui"]

    def test_a_record_that_lands_on_the_second_try_keeps_the_flip(self, api, monkeypatch):
        answers = [None, "evt-2"]
        monkeypatch.setattr(api.route, "publish_event", lambda event, **kw: answers.pop(0))
        status, _, _ = _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        assert status == 200
        assert api.repo.read_release_flags("default") == {"new-agents-ui": True}

    def test_a_no_op_needs_no_record_and_still_answers_200(self, api, monkeypatch):
        _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        tried = self._refuse(api, monkeypatch)
        status, _, _ = _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        assert status == 200
        assert tried == []

    def test_an_undo_that_fails_answers_500_and_names_the_flag(self, api, monkeypatch):
        self._refuse(api, monkeypatch)
        real = api.repo.update_release_flags
        calls = {"n": 0}

        def flaky(tenant_id, changes, *, actor=None):
            calls["n"] += 1
            if calls["n"] > 1:
                raise RuntimeError("table throttled")
            return real(tenant_id, changes, actor=actor)

        monkeypatch.setattr(api.repo, "update_release_flags", flaky)
        status, body, _ = _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        assert status == 500
        assert "new-agents-ui" in json.dumps(body)


class TestValuesOfFlagsThatLeftTheCatalog:
    """A flag is deleted from the catalog when its feature is released. Its stored value is
    never read again, and would come back to life if the key were ever reused."""

    def _store(self, api, values):
        api.repo.update_release_flags("default", values)

    def test_the_next_write_removes_them(self, api):
        self._store(api, {"gone-flag": True, "also-gone": False, "faster-search": False})
        status, _, _ = _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        assert status == 200
        assert api.repo.read_release_flags("default") == {
            "new-agents-ui": True,
            "faster-search": False,
        }

    def test_removing_them_publishes_nothing(self, api):
        self._store(api, {"gone-flag": True})
        _call(api, "PATCH", ADMIN, body={"flags": {"new-agents-ui": True}})
        assert [e.key for e in api.events] == ["new-agents-ui"]

    def test_a_refused_write_removes_nothing(self, api):
        self._store(api, {"gone-flag": True})
        status, _, _ = _call(api, "PATCH", ADMIN, body={"flags": {"no-such-flag": True}})
        assert status == 400
        assert api.repo.read_release_flags("default") == {"gone-flag": True}


def test_gate_is_the_same_function_system_settings_uses():
    from routes import release_flags as route
    from routes import system_settings

    assert route._require_platform_admin is system_settings._require_platform_admin
    with patch.object(
        system_settings,
        "get_current_context",
        return_value=RequestContext(tenant_id="t", user_id="u", permissions=["*:*"]),
    ):
        from shared_utilities.exceptions import ForbiddenError

        with pytest.raises(ForbiddenError):
            route._require_platform_admin()
