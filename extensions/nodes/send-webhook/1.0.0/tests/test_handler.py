"""send-webhook (1.0.0) against the REAL credential store and external client.

Only Secrets Manager and the socket are faked, so these tests check the bytes on the
wire — and that Media Lake's own inbound verifier accepts the signature.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from handler import build_request, webhook_id
from handler import handler as handler_fn
from medialake_node_core.credentials import ENV_VAR, CredentialStore, clear_credential_cache
from medialake_node_core.external_http import ExternalHttp, FetchRefusedError
from node_middleware import NodeContext, NodeInput, NodeThrottledError
from shared_utilities.webhooks import verify_standard_webhook

SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
ARN = "arn:aws:secretsmanager:us-east-1:123456789012:secret:m2-dev/t-1/integration/int-sign-AbC"


class FakeSecrets:
    def __init__(self, value: str = SECRET) -> None:
        self.value = value

    def get_secret_value(self, **_: Any) -> dict[str, Any]:
        return {"SecretString": json.dumps({"value": self.value}), "VersionId": "v1"}


class _Resp:
    def __init__(self, status: int) -> None:
        self.status = status
        self._body = b"{}"

    def getheaders(self) -> list[tuple[str, str]]:
        return [("Content-Type", "application/json")]

    def read(self, n: int = -1) -> bytes:
        chunk, self._body = self._body[:n], self._body[n:]
        return chunk


class Receiver:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.requests: list[dict[str, Any]] = []

    def factory(self, host: str, address: str, port: int, timeout: float) -> Any:
        receiver = self

        class _Conn:
            def request(self, method, path, body=None, headers=None):
                receiver.requests.append(
                    {
                        "method": method,
                        "host": host,
                        "path": path,
                        "body": body,
                        "headers": dict(headers or {}),
                    }
                )

            def getresponse(self):
                return _Resp(receiver.status)

            def close(self):
                pass

        return _Conn()


@pytest.fixture(autouse=True)
def _fresh():
    clear_credential_cache()
    yield
    clear_credential_cache()


def _ctx(
    receiver: Receiver,
    config: dict[str, Any],
    *,
    signed: bool = False,
    secrets: FakeSecrets | None = None,
    address: str = "93.184.216.34",
) -> NodeContext:
    env = {}
    if signed:
        env[ENV_VAR] = json.dumps(
            {
                "signing": {
                    "integrationId": "int-sign",
                    "secretArn": ARN,
                    "authMethod": "opaque",
                    "provider": "secure_value",
                    "hosts": [],
                }
            }
        )
    store = CredentialStore(env=env, secrets_client=secrets or FakeSecrets(), sleep=lambda _s: None)
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="send-webhook",
        instance_id="n_notify",
        version="1.0.0",
        config={"url": "https://hooks.example.com/in", **config},
        logger=logging.getLogger("test-send-webhook"),
        data_bucket="b",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
        credentials=store,
        external_http=ExternalHttp(
            credentials=store,
            resolver=lambda host, port: [address],
            connection_factory=receiver.factory,
            sleep=lambda _s: None,
        ),
    )


def _run(ctx, data=None):
    return handler_fn.__wrapped__(ctx, NodeInput(data=data or {"assetId": "a-1"}))


def test_unsigned_delivery_sends_upstream_data():
    receiver = Receiver()
    out = _run(_ctx(receiver, {"event_type": "asset.done"}))
    assert out.routing_key == "delivered"
    assert out.data["status_code"] == 200 and out.data["signed"] is False
    (req,) = receiver.requests
    assert req["method"] == "POST" and req["host"] == "hooks.example.com"
    body = json.loads(req["body"])
    assert body["type"] == "asset.done" and body["data"] == {"assetId": "a-1"}
    assert "webhook-signature" not in {k.lower() for k in req["headers"]}


def test_signed_delivery_verifies_with_the_standard_webhooks_verifier():
    receiver = Receiver()
    out = _run(_ctx(receiver, {"payload": {"hello": "world"}}, signed=True))
    assert out.data["signed"] is True
    (req,) = receiver.requests
    headers = {k.lower(): v for k, v in req["headers"].items()}
    verify_standard_webhook(
        [SECRET],
        msg_id=headers["webhook-id"],
        timestamp=headers["webhook-timestamp"],
        signature_header=headers["webhook-signature"],
        body=req["body"],
        now=int(headers["webhook-timestamp"]),
    )
    # The secret never travels.
    assert SECRET not in json.dumps(req["headers"]) and SECRET.encode() not in req["body"]


def test_webhook_id_is_stable_across_retries():
    a, b = Receiver(), Receiver()
    _run(_ctx(a, {}))
    _run(_ctx(b, {}))
    id_a = {k.lower(): v for k, v in a.requests[0]["headers"].items()}["webhook-id"]
    id_b = {k.lower(): v for k, v in b.requests[0]["headers"].items()}["webhook-id"]
    assert id_a == id_b == webhook_id(_ctx(Receiver(), {}))


def test_classifies_receiver_failures():
    with pytest.raises(NodeThrottledError):
        _run(_ctx(Receiver(429), {}))
    with pytest.raises(ConnectionError):
        _run(_ctx(Receiver(503), {}))
    with pytest.raises(ValueError):
        _run(_ctx(Receiver(400), {}))
    out = _run(_ctx(Receiver(410), {"fail_on_error": False}))
    assert out.routing_key == "rejected" and out.data["status_code"] == 410


def test_private_addresses_are_refused():
    receiver = Receiver()
    with pytest.raises(FetchRefusedError):
        _run(_ctx(receiver, {}, address="10.0.0.5"))
    assert receiver.requests == []


def test_reserved_headers_cannot_be_overridden():
    body, headers = build_request(
        event_type="t",
        data={},
        msg_id="msg_1",
        now=1_700_000_000,
        secret=None,
        extra_headers={"webhook-id": "spoofed", "X-Team": "media"},
    )
    assert headers["webhook-id"] == "msg_1" and headers["X-Team"] == "media"


def test_non_standard_secret_is_refused():
    with pytest.raises(ValueError):
        _run(_ctx(Receiver(), {}, signed=True, secrets=FakeSecrets("plain-secret")))


def test_http_url_is_refused():
    with pytest.raises(ValueError):
        _run(_ctx(Receiver(), {"url": "http://hooks.example.com/in"}))


class TestDeclaredOutputs:
    """Each handle's declared output_schema is held to what the handler returns."""

    _MANIFEST = json.loads((Path(__file__).resolve().parents[1] / "node-manifest.json").read_text())

    def test_delivered_matches_its_declared_shape(self):
        from medialake_node_core.output_contract import assert_output_matches_manifest

        for signed in (False, True):
            out = _run(_ctx(Receiver(), {}, signed=signed))
            assert out.routing_key == "delivered"
            assert_output_matches_manifest(
                out.data, self._MANIFEST, handle="delivered", label=f"signed={signed}"
            )

    def test_rejected_matches_its_declared_shape(self):
        from medialake_node_core.output_contract import assert_output_matches_manifest

        out = _run(_ctx(Receiver(410), {"fail_on_error": False}))
        assert out.routing_key == "rejected"
        assert_output_matches_manifest(out.data, self._MANIFEST, handle="rejected", label="410")
