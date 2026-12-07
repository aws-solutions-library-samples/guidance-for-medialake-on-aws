"""wait-for-callback (1.1.1): register, deliver, cancel on failure, and keep the URL secret.

Real ``submit_async_job`` / ``cancel_async_job`` (DynamoDB faked), real
``ExternalHttp`` (socket faked) and the real call recorder.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import build_delivery, callback_job_id, timeout_seconds
from handler import handler as handler_fn
from medialake_node_core import call_recorder, service_urls
from medialake_node_core.external_http import ExternalHttp
from node_middleware import NodeContext, NodeInput, NodePermanentError, NodeTransientError
from shared_utilities.webhooks import verify_standard_webhook

CALLBACK = "https://hooks.example.com/hooks/whk_SECRET_bearer_token"
SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"


class _Resp:
    def __init__(self, status: int) -> None:
        self.status = status
        self._body = b"{}"

    def getheaders(self) -> list[tuple[str, str]]:
        return [("Content-Type", "application/json")]

    def read(self, n: int = -1) -> bytes:
        chunk, self._body = self._body[: n if n >= 0 else None], b""
        return chunk


class Receiver:
    def __init__(self, *statuses: int) -> None:
        self.statuses = list(statuses) or [200]
        self.requests: list[dict[str, Any]] = []

    def factory(self, host: str, address: str, port: int, timeout: float) -> Any:
        receiver = self

        class _Conn:
            def request(self, method, path, body=None, headers=None):
                receiver.requests.append({"body": body, "headers": dict(headers or {})})
                call_recorder.record(
                    kind="http",
                    target=f"https://{host}{path}",
                    operation=method,
                    request={"body": call_recorder.parse_body(body)},
                )

            def getresponse(self):
                status = (
                    receiver.statuses.pop(0) if len(receiver.statuses) > 1 else receiver.statuses[0]
                )
                return _Resp(status)

            def close(self):
                pass

        return _Conn()


class _MintResponse:
    status_code = 201

    def json(self):
        return {"data": {"url": CALLBACK, "endpointId": "whk_x"}}


class _PlatformHttp:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.minted: list[dict[str, Any]] = []

    def post(self, url, json=None, **_):
        self.minted.append(json)
        if self.fail:
            r = MagicMock()
            r.status_code = 503
            return r
        call_recorder.record(
            kind="http", target=url, operation="POST", response={"body": _MintResponse().json()}
        )
        return _MintResponse()


class _Credentials:
    def __init__(self, secret: str | None) -> None:
        self._secret = secret

    def optional(self, field: str):
        return MagicMock(secret=self._secret) if self._secret else None


@pytest.fixture
def ddb(monkeypatch):
    client = MagicMock()
    import boto3

    monkeypatch.setattr(boto3, "client", lambda *_a, **_k: client)
    import handler as module

    monkeypatch.setattr(module, "_sleep", lambda s: None)
    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.com/v1")
    service_urls.reset_cache()
    call_recorder.start()
    yield client
    call_recorder.stop()
    service_urls.reset_cache()


def _ctx(receiver: Receiver, *, http=None, secret=None, **config) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="wait-for-callback",
        version="1.1.1",
        execution_id="exec-1",
        instance_id="n_wait",
        task_token="token-abc",
        data_bucket="bucket",
        execution_prefix="executions/t-1/p-1/exec-1/",
        config={"url": "https://approvals.example.com/hook", **config},
        logger=logging.getLogger("wait-for-callback-test"),
        http=http or _PlatformHttp(),
        credentials=_Credentials(secret),
        external_http=ExternalHttp(
            resolver=lambda host, port: ["93.184.216.34"],
            connection_factory=receiver.factory,
            sleep=lambda s: None,
            max_retries=0,
        ),
    )


def _run(ctx: NodeContext, data: dict | None = None):
    return handler_fn.__wrapped__(ctx, NodeInput(data=data or {"asset_id": "a-1"}))


def test_registers_then_delivers_a_signed_callback(ddb) -> None:
    receiver = Receiver(200)
    out = _run(_ctx(receiver, secret=SECRET))
    put = ddb.put_item.call_args.kwargs
    assert put["Item"]["task_token"] == {"S": "token-abc"}
    assert "whk_SECRET" not in json.dumps(put["Item"])  # the URL is not stored
    assert json.loads(put["Item"]["metadata"]["S"])["validate_output"] is True

    sent = receiver.requests[0]
    body = json.loads(sent["body"])
    assert body["data"]["callback"]["url"] == CALLBACK
    assert body["data"]["payload"] == {"asset_id": "a-1"}
    assert sent["headers"]["webhook-id"].startswith("cb_")
    verify_standard_webhook(
        [SECRET],
        msg_id=sent["headers"]["webhook-id"],
        timestamp=sent["headers"]["webhook-timestamp"],
        signature_header=sent["headers"]["webhook-signature"],
        body=sent["body"],
        now=int(sent["headers"]["webhook-timestamp"]),
    )
    assert SECRET.encode() not in sent["body"]
    assert out.data["status"] == "waiting"
    assert CALLBACK not in json.dumps(out.data)
    ddb.update_item.assert_not_called()


def test_transient_delivery_failures_are_retried_with_the_same_key(ddb) -> None:
    receiver = Receiver(503, 429, 200)
    _run(_ctx(receiver))
    keys = {r["headers"]["Idempotency-Key"] for r in receiver.requests}
    urls = {json.loads(r["body"])["data"]["callback"]["url"] for r in receiver.requests}
    assert len(receiver.requests) == 3 and len(keys) == 1 and urls == {CALLBACK}
    ddb.update_item.assert_not_called()


@pytest.mark.parametrize("statuses", [(404,), (500, 502, 503)])
def test_a_failed_delivery_cancels_the_wait_then_fails(ddb, statuses) -> None:
    receiver = Receiver(*statuses)
    with pytest.raises(NodePermanentError):
        _run(_ctx(receiver))
    update = ddb.update_item.call_args.kwargs
    assert update["ConditionExpression"] == "#status = :pending"
    assert update["ExpressionAttributeValues"][":cancelled"] == {"S": "cancelled"}


def test_a_refused_address_cancels_the_wait(ddb) -> None:
    receiver = Receiver(200)
    ctx = _ctx(receiver)
    ctx.external_http._resolve = lambda host, port: ["10.0.0.1"]
    with pytest.raises(NodePermanentError, match="refused"):
        _run(ctx)
    assert receiver.requests == []
    ddb.update_item.assert_called_once()


def test_a_mint_failure_parks_nothing(ddb) -> None:
    with pytest.raises(NodeTransientError):
        _run(_ctx(Receiver(200), http=_PlatformHttp(fail=True)))
    ddb.put_item.assert_not_called()


def test_the_url_never_reaches_the_recorded_calls(ddb) -> None:
    _run(_ctx(Receiver(200)))
    document = json.dumps(call_recorder.stop())
    call_recorder.start()
    assert "whk_SECRET_bearer_token" not in document
    assert "<callback url>" in document


def test_the_job_id_is_unique_per_attempt() -> None:
    def ctx(**k):
        base = {
            "execution_id": "e",
            "instance_id": "n",
            "chunk_index": None,
            "redrive_epoch": 0,
            "retry_attempt": 0,
        }
        return MagicMock(**{**base, **k})

    ids = {
        callback_job_id(ctx()),
        callback_job_id(ctx(redrive_epoch=1)),
        callback_job_id(ctx(retry_attempt=1)),
    }
    assert len(ids) == 3
    assert callback_job_id(ctx()) == callback_job_id(ctx())


@pytest.mark.parametrize(
    ("raw", "ok"),
    [(None, True), (300, True), (604800, True), (299, False), (604801, False), ("x", False)],
)
def test_timeout_bounds(raw, ok) -> None:
    if ok:
        assert timeout_seconds({"timeout_seconds": raw}) in (86400, 300, 604800)
    else:
        with pytest.raises(NodePermanentError):
            timeout_seconds({"timeout_seconds": raw})


def test_reserved_headers_cannot_be_overridden() -> None:
    _, headers = build_delivery(
        event_type="e",
        callback_url=CALLBACK,
        expires_at=0,
        context={},
        payload={},
        msg_id="cb_1",
        now=0,
        secret=None,
        extra_headers={"webhook-id": "forged", "X-A": "1"},
    )
    assert headers["webhook-id"] == "cb_1" and headers["X-A"] == "1"


def test_bad_url_fails_before_registering(ddb) -> None:
    with pytest.raises(NodePermanentError, match="https"):
        _run(_ctx(Receiver(200), url="http://insecure.example.com"))
    ddb.put_item.assert_not_called()
