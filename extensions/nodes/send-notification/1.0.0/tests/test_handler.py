"""send-notification 1.0.0: who is asked for, the cap sent, and how the answer is reported."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import handler as h  # noqa: E402
from handler import notification_key  # noqa: E402
from medialake_node_core import service_urls  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from medialake_node_core.service_errors import (  # noqa: E402
    ServiceDeniedError,
    ServiceRefusedError,
)
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
BASE = "https://api.example.com/v1"


@pytest.fixture(autouse=True)
def _base_url(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", BASE)
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


def _response(status: int, body: dict[str, Any]) -> MagicMock:
    return MagicMock(status_code=status, json=MagicMock(return_value=body))


class _Http:
    """Fake ctx.http: tenant settings on GET, the send route on POST."""

    def __init__(self, *, tenant_max=50, settings_status=200, send=None):
        self.tenant_max = tenant_max
        self.settings_status = settings_status
        self.send = send or _response(
            200,
            {
                "data": {
                    "results": [
                        {"userId": "u-1", "outcome": "delivered"},
                        {"userId": "u-2", "outcome": "filtered"},
                        {"userId": "u-3", "outcome": "not_found"},
                    ]
                }
            },
        )
        self.gets: list[str] = []
        self.posts: list[tuple[str, dict[str, Any]]] = []

    def get(self, url, **_):
        self.gets.append(url)
        if self.settings_status != 200:
            return _response(
                self.settings_status,
                {"error": {"code": "INTERNAL", "message": "boom"}},
            )
        return _response(
            200,
            {
                "data": {
                    "pipelines": {
                        "maxItemsPerStateChange": 100,
                        "maxNotificationRecipients": self.tenant_max,
                    }
                }
            },
        )

    def post(self, url, json=None, **_):
        self.posts.append((url, json))
        return self.send


def _ctx(http, *, execution_id="exec-1", triggered_by="", subject=("a-9",), **config):
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id=execution_id,
        instance_id="n_notify",
        correlation_id="c1",
        node_id="send-notification",
        version="1.0.0",
        node_run_id=f"nr-{execution_id}",
        config={"title": "Done", "body": "The batch is archived.", **config},
        logger=logging.getLogger("test-send-notification"),
        data_bucket="data",
        execution_prefix=f"executions/t1/p-1/{execution_id}/",
        subject_asset_ids=list(subject),
    )
    ctx.http = http
    # Added to NodeContext by another part; faked here.
    ctx.pipeline_name = "Archive"
    ctx.triggered_by = triggered_by
    return ctx


def _run(ctx):
    return h.handler.__wrapped__(ctx, NodeInput(data={}))


def _sent(http) -> dict[str, Any]:
    ((url, body),) = http.posts
    assert url == f"{BASE}/notifications/send"
    return body


def test_users_only():
    http = _Http()
    out = _run(_ctx(http, users=["u-1", "u-2", "u-3"]))
    body = _sent(http)
    assert body["recipientUserIds"] == ["u-1", "u-2", "u-3"]
    assert body["recipientTeamIds"] == []
    assert body["notificationType"] == "pipeline_message"
    assert body["title"] == "Done" and body["body"] == "The batch is archived."
    assert body["priority"] == "normal" and body["maxRecipients"] == 50
    assert http.gets == [f"{BASE}/tenants/t1/settings"]
    assert out.data["delivered"] == ["u-1"]
    assert out.data["filtered"] == ["u-2"]
    assert out.data["not_found"] == ["u-3"]
    assert out.data["counts"] == {"delivered": 1, "filtered": 1, "not_found": 1}
    assert out.data["run_starter"] == "not_requested"
    assert_output_matches_manifest(out.data, _MANIFEST, handle="sent")


def test_teams_only():
    http = _Http(send=_response(200, {"data": {"results": []}}))
    out = _run(_ctx(http, teams="team-a, team-b"))
    body = _sent(http)
    assert body["recipientUserIds"] == [] and body["recipientTeamIds"] == ["team-a", "team-b"]
    assert out.data["counts"] == {"delivered": 0, "filtered": 0, "not_found": 0}
    assert_output_matches_manifest(out.data, _MANIFEST, handle="sent")


def test_the_run_starter_is_added():
    http = _Http()
    out = _run(_ctx(http, triggered_by="u-starter", notify_run_starter=True, users=["u-1"]))
    assert _sent(http)["recipientUserIds"] == ["u-1", "u-starter"]
    assert out.data["run_starter"] == "added"


def test_the_run_starter_alone_is_enough():
    http = _Http()
    _run(_ctx(http, triggered_by="u-starter", notify_run_starter=True))
    assert _sent(http)["recipientUserIds"] == ["u-starter"]


def test_no_run_starter_with_other_recipients_is_skipped_and_said():
    http = _Http()
    out = _run(_ctx(http, triggered_by="", notify_run_starter=True, teams=["team-a"]))
    body = _sent(http)
    assert body["recipientUserIds"] == [] and body["recipientTeamIds"] == ["team-a"]
    assert out.data["run_starter"] == "skipped_no_starter"


def test_no_run_starter_and_nobody_else_fails_and_sends_nothing():
    http = _Http()
    with pytest.raises(NodePermanentError, match="no person started this run"):
        _run(_ctx(http, triggered_by="", notify_run_starter=True))
    assert http.posts == [] and http.gets == []


def test_no_recipients_at_all_fails():
    with pytest.raises(NodePermanentError, match="No recipients"):
        _run(_ctx(_Http()))


def test_max_recipients_above_the_tenant_value_keeps_the_tenant_value():
    http = _Http(tenant_max=20)
    _run(_ctx(http, users=["u-1"], max_recipients=150))
    assert _sent(http)["maxRecipients"] == 20


def test_max_recipients_below_the_tenant_value_lowers_it():
    http = _Http(tenant_max=20)
    _run(_ctx(http, users=["u-1"], max_recipients="5"))
    assert _sent(http)["maxRecipients"] == 5


def test_over_the_limit_the_step_fails_and_is_not_retried():
    over = _response(
        422,
        {
            "error": {
                "code": "RECIPIENT_LIMIT_EXCEEDED",
                "message": "62 recipients; the limit is 50",
                "details": {"recipients": 62, "maxRecipients": 50},
            }
        },
    )
    http = _Http(send=over)
    with pytest.raises(ServiceRefusedError) as err:
        _run(_ctx(http, teams=["big-team"]))
    assert err.value.status_code == 422 and err.value.code == "RECIPIENT_LIMIT_EXCEEDED"
    assert err.value.details == {"recipients": 62, "maxRecipients": 50}
    from medialake_node_core.errors import NodeTransientError

    assert not isinstance(err.value, NodeTransientError)
    assert len(http.posts) == 1


@pytest.mark.parametrize(
    "url",
    ["https://evil.example/x", "//evil.example/x", "assets/a-1", "/a\\b", "/javascript:x"],
)
def test_a_bad_action_url_fails_before_anything_is_read_or_sent(url):
    http = _Http()
    with pytest.raises(NodePermanentError, match="in-app path"):
        _run(_ctx(http, users=["u-1"], action_url=url))
    assert http.posts == [] and http.gets == []


def test_a_good_action_url_is_sent_as_is():
    http = _Http()
    _run(_ctx(http, users=["u-1"], action_url="/assets/a-1?tab=comments", group_key="g-1"))
    body = _sent(http)
    assert body["actionUrl"] == "/assets/a-1?tab=comments" and body["groupKey"] == "g-1"


def test_the_default_action_url_is_the_subject_asset_page():
    http = _Http()
    _run(_ctx(http, users=["u-1"], subject=("a-9",)))
    assert _sent(http)["actionUrl"] == "/assets/a-9"
    no_subject = _Http()
    _run(_ctx(no_subject, users=["u-1"], subject=()))
    assert "actionUrl" not in _sent(no_subject)


def test_the_same_step_run_twice_sends_the_same_key():
    first, second = _Http(), _Http()
    _run(_ctx(first, users=["u-1"]))
    retried = _ctx(second, users=["u-1"])
    retried.retry_attempt = 2
    retried.node_run_id = "nr-another-attempt"
    _run(retried)
    key = _sent(first)["idempotencyKey"]
    assert key == _sent(second)["idempotencyKey"] == notification_key("exec-1", "n_notify")
    other = _Http()
    _run(_ctx(other, users=["u-1"], execution_id="exec-2"))
    assert _sent(other)["idempotencyKey"] != key


def test_the_tenant_limit_read_failing_fails_the_step_and_sends_nothing():
    http = _Http(settings_status=500)
    with pytest.raises(Exception) as err:
        _run(_ctx(http, users=["u-1"]))
    from medialake_node_core.service_errors import ServiceCallError

    assert isinstance(err.value, ServiceCallError) and err.value.status_code == 500
    assert http.posts == []


def test_a_denied_send_is_typed():
    http = _Http(send=_response(403, {"error": {"code": "FORBIDDEN", "message": "no"}}))
    with pytest.raises(ServiceDeniedError):
        _run(_ctx(http, users=["u-1"]))


def test_a_bad_priority_fails():
    with pytest.raises(NodePermanentError, match="priority"):
        _run(_ctx(_Http(), users=["u-1"], priority="urgent"))


def _key_in_iteration(index):
    http = _Http()
    ctx = _ctx(http, users=["u-1"])
    ctx.chunk_index = index
    _run(ctx)
    return _sent(http)["idempotencyKey"]


def test_two_map_iterations_send_two_keys_and_a_retry_sends_one():
    assert _key_in_iteration(0) != _key_in_iteration(1)
    assert _key_in_iteration(1) == _key_in_iteration(1)
    assert _key_in_iteration(None) == notification_key("exec-1", "n_notify")


def test_the_text_false_does_not_add_the_run_starter():
    http = _Http()
    _run(_ctx(http, triggered_by="u-starter", notify_run_starter="false", users=["u-1"]))
    assert _sent(http)["recipientUserIds"] == ["u-1"]
    with pytest.raises(NodePermanentError, match="notify_run_starter must be true or false"):
        _run(_ctx(_Http(), triggered_by="u-starter", notify_run_starter="maybe", users=["u-1"]))


def test_a_separator_inside_an_id_cannot_make_two_keys_equal():
    assert notification_key("e|i", "x", "") != notification_key("e", "i|x", "")
