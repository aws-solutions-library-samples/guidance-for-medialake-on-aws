"""http-request 1.2.0: a node-type-scoped credential, every placement, host rules, no leaks.

Real CredentialStore (Secrets Manager faked) and real ExternalHttp (socket faked), so the
bytes on the wire and the refusals are the production ones.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from handler import handler as handler_fn
from medialake_node_core import call_recorder
from medialake_node_core.credentials import ENV_VAR, CredentialStore, clear_credential_cache
from medialake_node_core.external_http import ExternalHttp, FetchRefusedError
from node_middleware import NodeContext, NodeInput

ARN = "arn:aws:secretsmanager:us-east-1:111122223333:secret:m2-dev/t/integration/int-1-AbC"
TOKEN = "tok_live_0123456789abcdef"


class FakeSecrets:
    def __init__(self, value: dict[str, str]) -> None:
        self.value = value

    def get_secret_value(self, **_: Any) -> dict[str, Any]:
        return {"SecretString": json.dumps(self.value), "VersionId": "v1"}


class _Resp:
    def __init__(self, status: int, body: bytes, headers: list[tuple[str, str]]) -> None:
        self.status, self._body, self._headers = status, body, headers

    def getheaders(self):
        return self._headers

    def read(self, n: int = -1) -> bytes:
        chunk, self._body = (self._body, b"") if n < 0 else (self._body[:n], self._body[n:])
        return chunk


class Api:
    def __init__(self, link_to: str | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.link_to = link_to

    def factory(self, host: str, address: str, port: int, timeout: float) -> Any:
        api = self

        class _Conn:
            def request(self, method, path, body=None, headers=None):
                api.sent.append({"host": host, "path": path, "headers": dict(headers or {})})
                call_recorder.record(
                    kind="http",
                    target=f"https://{host}{path}",
                    operation=method,
                    request={"headers": call_recorder.headers(headers)},
                )

            def getresponse(self):
                headers = [("Content-Type", "application/json")]
                if api.link_to and len(api.sent) == 1:
                    headers.append(("Link", f'<{api.link_to}>; rel="next"'))
                return _Resp(200, b"[1]", headers)

            def close(self):
                pass

        return _Conn()


@pytest.fixture(autouse=True)
def _fresh():
    clear_credential_cache()
    call_recorder.start()
    yield
    call_recorder.stop()
    clear_credential_cache()


def _run(
    *,
    binding: dict[str, Any] | None,
    secret: dict[str, str] | None = None,
    api: Api | None = None,
    **config,
):
    api = api or Api()
    env = {ENV_VAR: json.dumps({"auth": binding})} if binding else {}
    store = CredentialStore(
        env=env, secrets_client=FakeSecrets(secret or {"apiKey": TOKEN}), sleep=lambda s: None
    )
    ctx = NodeContext(
        pipeline_id="p",
        correlation_id="c",
        tenant_id="t",
        node_id="http-request",
        version="1.2.0",
        execution_id="e",
        instance_id="n_call",
        config={"url": "https://api.example.com/v1/things", **config},
        logger=logging.getLogger("http-request-auth"),
        credentials=store,
        external_http=ExternalHttp(
            credentials=store,
            resolver=lambda h, p: ["93.184.216.34"],
            connection_factory=api.factory,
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
    return handler_fn.__wrapped__(ctx, NodeInput(data={})), api


def _bind(**extra) -> dict[str, Any]:
    return {
        "integrationId": "int-1",
        "secretArn": ARN,
        "authMethod": "api_key",
        "provider": "",
        "hosts": [],
        "anyHost": True,
        **extra,
    }


def test_bearer_by_default() -> None:
    _, api = _run(binding=_bind())
    assert api.sent[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"


def test_named_header_with_prefix() -> None:
    _, api = _run(binding=_bind(), authPlacement="header", authName="X-Api-Key", authPrefix="Key ")
    assert api.sent[0]["headers"]["X-Api-Key"] == f"Key {TOKEN}"


def test_query_parameter() -> None:
    out, api = _run(binding=_bind(), authPlacement="query", authName="api_key")
    assert f"api_key={TOKEN}" in api.sent[0]["path"]
    assert TOKEN not in json.dumps(out.data)


def test_basic_auth() -> None:
    import base64

    _, api = _run(
        binding=_bind(authMethod="basic_auth"),
        secret={"username": "svc", "password": "p4ssw0rd-long-enough"},
        authPlacement="basic",
    )
    expected = base64.b64encode(b"svc:p4ssw0rd-long-enough").decode()
    assert api.sent[0]["headers"]["Authorization"] == f"Basic {expected}"


def test_no_credential_sends_none() -> None:
    _, api = _run(binding=None)
    assert "Authorization" not in api.sent[0]["headers"]


def test_the_integrations_hosts_are_enforced() -> None:
    with pytest.raises(FetchRefusedError, match="may not be sent to api.example.com"):
        _run(binding=_bind(hosts=["*.partner.example.org"], anyHost=False))
    clear_credential_cache()  # the store caches by ARN; a node Lambda has one binding
    _, api = _run(binding=_bind(hosts=["*.example.com"], anyHost=False))
    assert api.sent[0]["headers"]["Authorization"].startswith("Bearer ")


def test_every_page_carries_it_and_paging_stays_on_the_host() -> None:
    api = Api(link_to="https://api.example.com/v1/things?page=2")
    out, api = _run(binding=_bind(), api=api, paginate="link_header")
    assert out.data["pages"] == 2
    assert all(s["headers"]["Authorization"] == f"Bearer {TOKEN}" for s in api.sent)


def test_a_key_pasted_into_headers_is_refused() -> None:
    with pytest.raises(FetchRefusedError, match="carries a credential outside auth"):
        _run(binding=_bind(), headers={"X-Copy": TOKEN})


def test_the_recorded_calls_never_hold_the_token() -> None:
    _run(binding=_bind())
    document = json.dumps(call_recorder.stop())
    call_recorder.start()
    assert TOKEN not in document


@pytest.mark.parametrize(
    ("config", "match"),
    [
        ({"authPlacement": "header"}, "Header or Parameter Name"),
        ({"authPlacement": "query"}, "Header or Parameter Name"),
        ({"authPlacement": "header", "authName": "Host"}, "cannot be sent as Host"),
        ({"authPlacement": "weird"}, "authPlacement"),
        ({"headers": {"Authorization": "x"}}, "Headers also sets Authorization"),
    ],
)
def test_bad_auth_configuration(config, match) -> None:
    with pytest.raises(ValueError, match=match):
        _run(binding=_bind(), **config)


class EchoApi(Api):
    """Sends the request's Authorization header back, as httpbin /bearer does."""

    def factory(self, host: str, address: str, port: int, timeout: float) -> Any:
        conn = super().factory(host, address, port, timeout)
        api = self

        def getresponse():
            auth = api.sent[-1]["headers"].get("Authorization", "")
            body = json.dumps({"authenticated": True, "token": auth.removeprefix("Bearer "),
                               "nested": [{"echo": auth}]}).encode()
            return _Resp(200, body, [("Content-Type", "application/json"), ("ETag", TOKEN)])

        conn.getresponse = getresponse
        return conn


def test_a_credential_the_api_echoes_back_is_redacted() -> None:
    """1.3.1. Seen live with httpbin /bearer: 1.3.0 failed the step, because the
    middleware refuses to write a credential to S3."""
    from medialake_node_core import redaction

    redaction.activate()
    try:
        out, _ = _run(binding=_bind(), api=EchoApi())
        document = json.dumps(out.data)
        # What the middleware checks before it writes output.json.
        redaction.assert_no_secret(document, where="output.json")
    finally:
        redaction.deactivate()
    assert TOKEN not in document
    assert out.data["body"]["authenticated"] is True
    assert out.data["body"]["token"] != ""  # a label stands in for the value


def test_echoed_items_are_redacted_before_they_are_written() -> None:
    from medialake_node_core import redaction

    written: dict[str, Any] = {}

    class _Echo(Api):
        def factory(self, host, address, port, timeout):
            conn = super().factory(host, address, port, timeout)
            api = self

            def getresponse():
                tok = api.sent[-1]["headers"]["Authorization"].removeprefix("Bearer ")
                return _Resp(200, json.dumps([{"seen": tok}]).encode(), [("Content-Type", "application/json")])

            conn.getresponse = getresponse
            return conn

    redaction.activate()
    try:
        import handler as h

        real = h.redaction.redact
        out, _ = _run(binding=_bind(), api=_Echo(), paginate="page", pageParam="p", maxPages=1)
        written["items"] = out.data["items"]
        assert real is h.redaction.redact
    finally:
        redaction.deactivate()
    assert TOKEN not in json.dumps(written)
