"""http-request 1.3.1: an OAuth 2.0 client-credentials integration, end to end.

Real CredentialStore and ExternalHttp (Secrets Manager and sockets faked): the token
exchange, where the secret and the token go, and what reaches the step's output and
the Calls tab.
"""

from __future__ import annotations

import base64
import json
import logging
from typing import Any

import pytest
from handler import handler as handler_fn
from medialake_node_core import call_recorder, oauth2, redaction
from medialake_node_core.credentials import ENV_VAR, CredentialStore, clear_credential_cache
from medialake_node_core.external_http import ExternalHttp
from node_middleware import NodeContext, NodeInput

ARN = "arn:aws:secretsmanager:us-east-1:111122223333:secret:m2-dev/t/integration/int-9-AbC"
CLIENT_SECRET = "client-secret-0123456789"
TOKEN = "access-token-abcdefghijklmnop"
SECRET = {
    "clientId": "ml-client",
    "clientSecret": CLIENT_SECRET,
    "tokenUrl": "https://login.example.com/oauth2/token",
    "scopes": "things.read",
}


class _Secrets:
    def get_secret_value(self, **_: Any) -> dict[str, Any]:
        return {"SecretString": json.dumps(SECRET), "VersionId": "v1"}


class _Resp:
    def __init__(self, status: int, body: bytes) -> None:
        self.status, self._body = status, body

    def getheaders(self):
        return [("Content-Type", "application/json")]

    def read(self, n: int = -1) -> bytes:
        chunk, self._body = (self._body, b"") if n < 0 else (self._body[:n], self._body[n:])
        return chunk


class Net:
    def __init__(self, api_statuses: list[int] | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.api_statuses = list(api_statuses or [200])

    def factory(self, host: str, address: str, port: int, timeout: float) -> Any:
        net = self

        class _Conn:
            def request(self, method, path, body=None, headers=None):
                net.sent.append(
                    {
                        "host": host,
                        "method": method,
                        "path": path,
                        "headers": dict(headers or {}),
                        "body": (body or b"").decode(),
                    }
                )

            def getresponse(self):
                if net.sent[-1]["host"] == "login.example.com":
                    n = sum(1 for s in net.sent if s["host"] == "login.example.com")
                    body = {
                        "access_token": f"{TOKEN}{n}",
                        "token_type": "bearer",
                        "expires_in": 3600,
                    }
                    return _Resp(200, json.dumps(body).encode())
                status = (
                    net.api_statuses.pop(0) if len(net.api_statuses) > 1 else net.api_statuses[0]
                )
                return _Resp(status, b'{"things": [1, 2]}')

            def close(self):
                pass

        return _Conn()

    def to(self, host: str) -> list[dict[str, Any]]:
        return [s for s in self.sent if s["host"] == host]


@pytest.fixture(autouse=True)
def _fresh():
    clear_credential_cache()
    oauth2.clear_token_cache()
    redaction.activate()
    call_recorder.start()
    yield
    call_recorder.stop()
    redaction.deactivate()
    clear_credential_cache()
    oauth2.clear_token_cache()


def _run(net: Net, **config):
    binding = {
        "integrationId": "int-9",
        "secretArn": ARN,
        "authMethod": "oauth2_client_credentials",
        "provider": "",
        "hosts": [],
        "anyHost": True,
    }
    store = CredentialStore(
        env={ENV_VAR: json.dumps({"auth": binding})},
        secrets_client=_Secrets(),
        sleep=lambda s: None,
    )
    ctx = NodeContext(
        pipeline_id="p",
        correlation_id="c",
        tenant_id="t",
        node_id="http-request",
        version="1.3.1",
        execution_id="e",
        instance_id="n_call",
        config={"url": "https://api.example.com/v1/things", "failOnError": False, **config},
        logger=logging.getLogger("http-request-oauth2"),
        credentials=store,
        external_http=ExternalHttp(
            credentials=store,
            resolver=lambda h, p: ["93.184.216.34"],
            connection_factory=net.factory,
            sleep=lambda s: None,
            max_retries=0,
        ),
    )

    class _S3:
        def node_artifact_uri(self, i, n):
            return f"s3://b/x/nodes/{i}/artifacts/{n}"

        def put_json(self, uri, data):
            pass

    ctx.s3 = _S3()
    return handler_fn.__wrapped__(ctx, NodeInput(data={}))


def test_the_token_is_exchanged_and_sent_as_bearer() -> None:
    net = Net()
    out = _run(net)
    assert out.data["status"] == 200
    (exchange,) = net.to("login.example.com")
    expected = base64.b64encode(f"ml-client:{CLIENT_SECRET}".encode()).decode()
    assert exchange["headers"]["Authorization"] == f"Basic {expected}"
    assert "scope=things.read" in exchange["body"]
    (call,) = net.to("api.example.com")
    assert call["headers"]["Authorization"] == f"Bearer {TOKEN}1"
    assert CLIENT_SECRET not in json.dumps(call)


def test_in_a_named_header() -> None:
    net = Net()
    _run(net, authPlacement="header", authName="X-Access-Token", authPrefix="")
    (call,) = net.to("api.example.com")
    assert call["headers"]["X-Access-Token"] == f"{TOKEN}1"
    assert "Authorization" not in call["headers"]


def test_a_rejected_token_is_renewed_once() -> None:
    net = Net(api_statuses=[401, 200])
    assert _run(net).data["status"] == 200
    assert [c["headers"]["Authorization"] for c in net.to("api.example.com")] == [
        f"Bearer {TOKEN}1",
        f"Bearer {TOKEN}2",
    ]


@pytest.mark.parametrize("placement", ["query", "basic"])
def test_query_and_basic_are_refused_for_oauth(placement) -> None:
    with pytest.raises(ValueError, match="Bearer token or in a header"):
        _run(Net(), authPlacement=placement, authName="token")


def test_neither_the_token_nor_the_secret_reaches_output_or_calls() -> None:
    out = _run(Net())
    calls = redaction.redact(call_recorder.stop())
    call_recorder.start()
    for text in (json.dumps(out.data), json.dumps(calls)):
        assert CLIENT_SECRET not in text and f"{TOKEN}1" not in text
