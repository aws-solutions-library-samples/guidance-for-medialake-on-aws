"""OAuth 2.0 client-credentials node credentials (``medialake_node_core.oauth2``)."""

from __future__ import annotations

import base64
import json
import urllib.parse
from typing import Any

import pytest
from medialake_node_core import oauth2, redaction
from medialake_node_core.credentials import ENV_VAR, CredentialStore, clear_credential_cache
from medialake_node_core.errors import NodeCredentialError
from medialake_node_core.external_http import ExternalHttp, FetchRefusedError

ARN = "arn:aws:secretsmanager:us-east-1:111122223333:secret:m2-dev/t/integration/i-Oauth1"
CLIENT_ID = "media-lake-client"
CLIENT_SECRET = "client-secret-0123456789"
TOKEN = "access-token-abcdefghijklmnop"
TOKEN_2 = "access-token-zyxwvutsrqponmlk"
PUBLIC = "93.184.216.34"


class FakeSecrets:
    def __init__(self, **extra: Any) -> None:
        self.version = "v1"
        self.doc = {
            "clientId": CLIENT_ID,
            "clientSecret": CLIENT_SECRET,
            "tokenUrl": "https://auth.example.com/oauth/token",
            "scopes": ["media.read", "media.write"],
            **extra,
        }
        self.reads = 0

    def get_secret_value(self, **_: Any) -> dict[str, Any]:
        self.reads += 1
        return {"SecretString": json.dumps(self.doc), "VersionId": self.version}


class _Response:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    def getheaders(self) -> list[tuple[str, str]]:
        return [("content-type", "application/json")]

    def read(self, n: int = -1) -> bytes:
        chunk, self._body = (self._body, b"") if n < 0 else (self._body[:n], self._body[n:])
        return chunk


class Server:
    """Scripted responses per host; records method, path, headers and body."""

    def __init__(self) -> None:
        self.routes: dict[str, list[tuple[int, Any]]] = {}
        self.sent: list[dict[str, Any]] = []

    def on(self, host: str, *responses: tuple[int, Any]) -> None:
        self.routes.setdefault(host, []).extend(responses)

    def factory(self, host: str, address: str, port: int, timeout: float) -> Any:
        server = self

        class _Conn:
            def request(
                self, method: str, path: str, body: Any = None, headers: Any = None
            ) -> None:
                server.sent.append(
                    {
                        "host": host,
                        "method": method,
                        "path": path,
                        "headers": dict(headers or {}),
                        "body": (body or b"").decode(),
                    }
                )

            def getresponse(self) -> _Response:
                queue = server.routes.get(host) or [(200, {})]
                status, payload = queue.pop(0) if len(queue) > 1 else queue[0]
                body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                return _Response(status, body)

            def close(self) -> None:
                pass

        return _Conn()

    def to(self, host: str) -> list[dict[str, Any]]:
        return [s for s in self.sent if s["host"] == host]


@pytest.fixture(autouse=True)
def _fresh_caches():
    clear_credential_cache()
    oauth2.clear_token_cache()
    yield
    clear_credential_cache()
    oauth2.clear_token_cache()


def _store(secrets: FakeSecrets, hosts: list[str] | None = None) -> CredentialStore:
    env = {
        ENV_VAR: json.dumps(
            {
                "auth": {
                    "integrationId": "i-oauth",
                    "secretArn": ARN,
                    "authMethod": "oauth2_client_credentials",
                    "hosts": hosts if hosts is not None else ["api.example.com"],
                }
            }
        )
    }
    return CredentialStore(env=env, secrets_client=secrets, sleep=lambda _s: None)


def _client(
    server: Server, store: CredentialStore, clock: list[float] | None = None
) -> ExternalHttp:
    ticks = clock if clock is not None else [1000.0]
    return ExternalHttp(
        credentials=store,
        resolver=lambda host, port: [PUBLIC],
        connection_factory=server.factory,
        sleep=lambda _s: None,
        clock=lambda: ticks[0],
    )


def _token(value: str = TOKEN, expires_in: int = 3600) -> tuple[int, Any]:
    return 200, {"access_token": value, "token_type": "Bearer", "expires_in": expires_in}


def test_exchanges_the_client_credentials_and_sends_the_token() -> None:
    server, secrets = Server(), FakeSecrets(audience="https://api.example.com")
    server.on("auth.example.com", _token())
    server.on("api.example.com", (200, {"ok": True}))
    store = _store(secrets)
    auth = store.require("auth").as_oauth2()
    assert _client(server, store).get("https://api.example.com/v1/items", auth=auth).ok

    (exchange,) = server.to("auth.example.com")
    basic = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    assert exchange["method"] == "POST" and exchange["path"] == "/oauth/token"
    assert exchange["headers"]["Authorization"] == f"Basic {basic}"
    form = dict(urllib.parse.parse_qsl(exchange["body"]))
    assert form == {
        "grant_type": "client_credentials",
        "scope": "media.read media.write",
        "audience": "https://api.example.com",
    }
    (call,) = server.to("api.example.com")
    assert call["headers"]["Authorization"] == f"Bearer {TOKEN}"
    # The client secret never goes to the API host.
    assert CLIENT_SECRET not in json.dumps(call)


def test_the_token_is_reused_until_shortly_before_it_expires() -> None:
    server, secrets = Server(), FakeSecrets()
    server.on("auth.example.com", _token(TOKEN, 300), _token(TOKEN_2, 300))
    store = _store(secrets)
    auth = store.require("auth").as_oauth2()
    clock = [1000.0]
    client = _client(server, store, clock)
    client.get("https://api.example.com/a", auth=auth)
    clock[0] += 200  # within 300 s less the 60 s margin
    client.get("https://api.example.com/b", auth=auth)
    assert len(server.to("auth.example.com")) == 1
    clock[0] += 50  # now past expires_in - 60
    client.get("https://api.example.com/c", auth=auth)
    assert len(server.to("auth.example.com")) == 2
    bearer = [s["headers"]["Authorization"] for s in server.to("api.example.com")]
    assert bearer == [f"Bearer {TOKEN}", f"Bearer {TOKEN}", f"Bearer {TOKEN_2}"]


def test_a_rejected_token_is_replaced_once() -> None:
    server, secrets = Server(), FakeSecrets()
    server.on("auth.example.com", _token(TOKEN), _token(TOKEN_2))
    server.on("api.example.com", (401, {}), (200, {}))
    store = _store(secrets)
    result = _client(server, store).get(
        "https://api.example.com/x", auth=store.require("auth").as_oauth2()
    )
    assert result.ok
    bearer = [s["headers"]["Authorization"] for s in server.to("api.example.com")]
    assert bearer == [f"Bearer {TOKEN}", f"Bearer {TOKEN_2}"]


def test_a_token_rejected_twice_is_returned_not_retried_forever() -> None:
    server, secrets = Server(), FakeSecrets()
    server.on("auth.example.com", _token(TOKEN), _token(TOKEN_2))
    server.on("api.example.com", (403, {}))
    store = _store(secrets)
    result = _client(server, store).get(
        "https://api.example.com/x", auth=store.require("auth").as_oauth2()
    )
    assert result.status == 403 and len(server.to("api.example.com")) == 2


def test_falls_back_to_credentials_in_the_body_on_invalid_client() -> None:
    server, secrets = Server(), FakeSecrets()
    server.on("auth.example.com", (401, {"error": "invalid_client"}), _token())
    store = _store(secrets)
    _client(server, store).get("https://api.example.com/x", auth=store.require("auth").as_oauth2())
    first, second = server.to("auth.example.com")
    assert first["headers"]["Authorization"].startswith("Basic ")
    assert "Authorization" not in second["headers"]
    form = dict(urllib.parse.parse_qsl(second["body"]))
    assert form["client_id"] == CLIENT_ID and form["client_secret"] == CLIENT_SECRET
    assert form["grant_type"] == "client_credentials"


def test_a_refused_exchange_is_a_credential_error_naming_the_code() -> None:
    server, secrets = Server(), FakeSecrets()
    server.on("auth.example.com", (400, {"error": "invalid_scope"}))
    store = _store(secrets)
    with pytest.raises(NodeCredentialError, match="invalid_scope") as raised:
        _client(server, store).get(
            "https://api.example.com/x", auth=store.require("auth").as_oauth2()
        )
    assert CLIENT_SECRET not in str(raised.value)
    assert server.to("api.example.com") == []


@pytest.mark.parametrize(
    "payload",
    [{"token_type": "Bearer"}, {"access_token": TOKEN, "token_type": "mac"}, b"<html>"],
)
def test_an_unusable_token_response_is_refused(payload) -> None:
    server, secrets = Server(), FakeSecrets()
    server.on("auth.example.com", (200, payload))
    store = _store(secrets)
    with pytest.raises(NodeCredentialError):
        _client(server, store).get(
            "https://api.example.com/x", auth=store.require("auth").as_oauth2()
        )


def test_the_token_and_secret_are_redacted() -> None:
    server, secrets = Server(), FakeSecrets()
    server.on("auth.example.com", _token())
    redaction.activate()
    try:
        store = _store(secrets)
        _client(server, store).get(
            "https://api.example.com/x", auth=store.require("auth").as_oauth2()
        )
        scrubbed = redaction.scrub(f"token={TOKEN} secret={CLIENT_SECRET}")
    finally:
        redaction.deactivate()
    assert TOKEN not in scrubbed and CLIENT_SECRET not in scrubbed


def test_the_client_secret_goes_only_to_the_token_host() -> None:
    server, secrets = Server(), FakeSecrets()
    store = _store(secrets)
    cred = store.require("auth")
    # The API host is not the token host: the exchange's own auth refuses it.
    endpoint_auth = oauth2._TokenEndpointAuth(cred, placement="basic", name="Authorization")
    assert endpoint_auth.allows("auth.example.com")
    assert not endpoint_auth.allows("api.example.com")
    with pytest.raises(FetchRefusedError):
        _client(server, store).request("POST", "https://api.example.com/token", auth=endpoint_auth)


def test_host_binding_still_applies_to_the_api() -> None:
    server, secrets = Server(), FakeSecrets()
    store = _store(secrets, hosts=["api.example.com"])
    with pytest.raises(FetchRefusedError, match="may not be sent"):
        _client(server, store).get(
            "https://other.example.org/x", auth=store.require("auth").as_oauth2()
        )
    assert server.sent == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"clientId": ""}, "clientId"),
        ({"tokenUrl": "http://auth.example.com/t"}, "https 'tokenUrl'"),
    ],
)
def test_a_malformed_secret_is_named(change, message) -> None:
    secrets = FakeSecrets()
    secrets.doc.update(change)
    with pytest.raises(NodeCredentialError, match=message):
        _store(secrets).require("auth")


def test_space_separated_scopes_are_accepted() -> None:
    secrets = FakeSecrets(scopes="a b,c")
    assert _store(secrets).require("auth").oauth.scopes == ("a", "b", "c")


def test_a_non_oauth_credential_cannot_be_sent_as_oauth2() -> None:
    env = {
        ENV_VAR: json.dumps(
            {
                "k": {
                    "integrationId": "i",
                    "secretArn": ARN + "k",
                    "authMethod": "api_key",
                    "hosts": ["x.example"],
                }
            }
        )
    }

    class _S:
        def get_secret_value(self, **_: Any) -> dict[str, Any]:
            return {"SecretString": json.dumps({"apiKey": "an-api-key-123"}), "VersionId": "v"}

    cred = CredentialStore(env=env, secrets_client=_S(), sleep=lambda _s: None).require("k")
    with pytest.raises(NodeCredentialError, match=r"not an OAuth 2\.0"):
        cred.as_oauth2()
