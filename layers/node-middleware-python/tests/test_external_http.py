"""``ctx.external_http``: fetch policy, host binding, redirects, and rotation retry.

No network: the resolver and connection factory are replaced, and every request the
client would send is recorded.

"""

from __future__ import annotations

import json
import urllib.parse
from typing import Any

import pytest
from medialake_node_core import redaction
from medialake_node_core.credentials import ENV_VAR, CredentialStore
from medialake_node_core.external_http import (
    ExternalHttp,
    FetchRefusedError,
    TransientFetchError,
    is_public_address,
)

ARN = "arn:aws:secretsmanager:us-east-1:111122223333:secret:m2-dev/t/integration/i-AbCdEf"
KEY = "live-api-key-0123456789"
ROTATED = "rotated-key-9876543210"
PUBLIC = "93.184.216.34"


class FakeSecrets:
    def __init__(self) -> None:
        self.value, self.version = KEY, "v1"

    def get_secret_value(self, **_: Any) -> dict[str, Any]:
        return {"SecretString": json.dumps({"apiKey": self.value}), "VersionId": self.version}


class _Response:
    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.status = status
        self._headers = headers
        self._body = body

    def getheaders(self) -> list[tuple[str, str]]:
        return list(self._headers.items())

    def read(self, n: int = -1) -> bytes:
        chunk, self._body = (self._body, b"") if n < 0 else (self._body[:n], self._body[n:])
        return chunk


class Server:
    """Scripted responses keyed by host; records every request sent."""

    def __init__(self) -> None:
        self.routes: dict[str, list[tuple[int, dict[str, str], bytes]]] = {}
        self.sent: list[dict[str, Any]] = []
        self.connected: list[tuple[str, str]] = []

    def on(self, host: str, *responses: tuple[int, dict[str, str], bytes]) -> None:
        self.routes.setdefault(host, []).extend(responses)

    def factory(self, host: str, address: str, port: int, timeout: float) -> Any:
        server = self
        server.connected.append((host, address))

        class _Conn:
            def request(
                self, method: str, path: str, body: Any = None, headers: Any = None
            ) -> None:
                server.sent.append(
                    {"host": host, "method": method, "path": path, "headers": dict(headers or {})}
                )

            def getresponse(self) -> _Response:
                queue = server.routes.get(host) or [(200, {}, b"{}")]
                status, headers, body = queue.pop(0) if len(queue) > 1 else queue[0]
                return _Response(status, headers, body)

            def close(self) -> None:
                pass

        return _Conn()


@pytest.fixture()
def server() -> Server:
    return Server()


@pytest.fixture()
def secrets() -> FakeSecrets:
    return FakeSecrets()


@pytest.fixture()
def store(secrets: FakeSecrets) -> CredentialStore:
    env = {
        ENV_VAR: json.dumps(
            {
                "europeanaIntegration": {
                    "integrationId": "i-1",
                    "secretArn": ARN,
                    "authMethod": "api_key",
                    "hosts": ["api.europeana.eu"],
                },
                "dplaIntegration": {
                    "integrationId": "i-2",
                    "secretArn": ARN + "2",
                    "authMethod": "api_key",
                    "hosts": ["api.dp.la"],
                },
            }
        )
    }
    return CredentialStore(env=env, secrets_client=secrets, sleep=lambda _s: None)


def _client(server: Server, store: CredentialStore | None = None, **kwargs: Any) -> ExternalHttp:
    resolver = kwargs.pop("resolver", lambda host, port: [PUBLIC])
    return ExternalHttp(
        credentials=store,
        resolver=resolver,
        connection_factory=server.factory,
        sleep=lambda _s: None,
        **kwargs,
    )


def _everything_sent(server: Server) -> str:
    return json.dumps(server.sent)


class TestFetchPolicy:
    def test_non_https_is_refused(self, server: Server) -> None:
        with pytest.raises(FetchRefusedError, match="non-https"):
            _client(server).get("http://example.org/x")
        assert server.sent == []

    @pytest.mark.parametrize(
        "address",
        ["127.0.0.1", "10.0.0.5", "169.254.169.254", "100.64.0.1", "::1", "::ffff:127.0.0.1"],
    )
    def test_non_public_addresses_are_refused(self, server: Server, address: str) -> None:
        client = _client(server, resolver=lambda h, p: [address])
        with pytest.raises(FetchRefusedError, match="non-public"):
            client.get("https://example.org/x")
        assert server.connected == []

    def test_one_private_address_among_public_ones_is_refused(self, server: Server) -> None:
        client = _client(server, resolver=lambda h, p: [PUBLIC, "10.0.0.1"])
        with pytest.raises(FetchRefusedError):
            client.get("https://example.org/x")

    def test_connection_goes_to_the_checked_address(self, server: Server) -> None:
        _client(server).get("https://example.org/x")
        assert server.connected == [("example.org", PUBLIC)]

    def test_redirect_to_a_private_host_is_refused(self, server: Server) -> None:
        server.on("example.org", (302, {"location": "https://internal.test/"}, b""))
        resolver = {"example.org": [PUBLIC], "internal.test": ["10.1.1.1"]}
        client = _client(server, resolver=lambda h, p: resolver[h])
        with pytest.raises(FetchRefusedError):
            client.get("https://example.org/x")

    def test_too_many_redirects(self, server: Server) -> None:
        server.on("example.org", (302, {"location": "https://example.org/again"}, b""))
        with pytest.raises(FetchRefusedError, match="redirects"):
            _client(server).get("https://example.org/x")

    def test_declared_length_over_the_cap_is_refused(self, server: Server) -> None:
        server.on("example.org", (200, {"content-length": "999999"}, b""))
        with pytest.raises(FetchRefusedError, match="declared"):
            _client(server).get("https://example.org/x", max_bytes=10)

    def test_streamed_body_over_the_cap_is_refused(self, server: Server) -> None:
        server.on("example.org", (200, {}, b"x" * 100))
        with pytest.raises(FetchRefusedError, match="more than"):
            _client(server).get("https://example.org/x", max_bytes=10)

    def test_non_2xx_is_returned(self, server: Server) -> None:
        server.on("example.org", (404, {}, b"no"))
        assert _client(server).get("https://example.org/x").status == 404

    def test_is_public_address(self) -> None:
        assert is_public_address(PUBLIC)
        assert not is_public_address("not-an-ip")


class TestRetries:
    def test_get_retries_5xx_then_raises_transient(self, server: Server) -> None:
        server.on("example.org", (503, {}, b""))
        with pytest.raises(TransientFetchError, match="3 attempts"):
            _client(server).get("https://example.org/x")
        assert len(server.sent) == 3

    def test_post_is_not_retried_on_5xx(self, server: Server) -> None:
        server.on("example.org", (503, {}, b""))
        assert _client(server).post_json("https://example.org/x", {"a": 1}).status == 503
        assert len(server.sent) == 1

    def test_exhausted_rate_limit_says_so(self, server: Server) -> None:
        server.on("example.org", (429, {"retry-after": "7"}, b""))
        with pytest.raises(TransientFetchError) as info:
            _client(server).get("https://example.org/x")
        assert (info.value.status, info.value.retry_after) == (429, "7")

    def test_429_honours_retry_after(self, server: Server) -> None:
        sleeps: list[float] = []
        server.on("example.org", (429, {"retry-after": "3"}, b""), (200, {}, b"ok"))
        client = ExternalHttp(
            resolver=lambda h, p: [PUBLIC], connection_factory=server.factory, sleep=sleeps.append
        )
        assert client.get("https://example.org/x").ok
        assert sleeps == [3.0]

    def test_exhausted_budget_raises_transient_before_sending(self, server: Server) -> None:
        now = [100.0]
        client = _client(server, deadline=100.0, clock=lambda: now[0])
        with pytest.raises(TransientFetchError, match="budget"):
            client.get("https://example.org/x")
        assert server.sent == []

    def test_budget_can_only_shorten_the_deadline(self, server: Server) -> None:
        now = [0.0]
        client = _client(server, deadline=50.0, clock=lambda: now[0])
        assert client.with_budget(10).remaining() == 10.0
        assert client.with_budget(500).remaining() == 50.0
        assert _client(server, clock=lambda: now[0]).with_budget(5).remaining() == 5.0

    def test_transport_error_messages_do_not_quote_the_url(self, server: Server, store) -> None:
        def broken(*_a: Any) -> Any:
            raise OSError(f"connect failed for https://api.dp.la/?api_key={KEY}")

        client = ExternalHttp(
            credentials=store,
            resolver=lambda h, p: [PUBLIC],
            connection_factory=broken,
            sleep=lambda _s: None,
        )
        auth = store.require("dplaIntegration").as_query("api_key")
        with pytest.raises(TransientFetchError) as info:
            client.get("https://api.dp.la/v2/items", auth=auth)
        assert KEY not in str(info.value)
        assert info.value.__cause__ is None


class TestCredentials:
    def test_header_credential_is_attached_for_a_declared_host(self, server, store) -> None:
        auth = store.require("europeanaIntegration").as_header("X-Api-Key")
        _client(server, store).get("https://api.europeana.eu/record/v2/search.json", auth=auth)
        assert server.sent[0]["headers"]["X-Api-Key"] == KEY

    def test_undeclared_host_is_refused_before_anything_is_sent(self, server, store) -> None:
        auth = store.require("europeanaIntegration").as_header("X-Api-Key")
        with pytest.raises(FetchRefusedError, match="may not be sent"):
            _client(server, store).get("https://evil.example/", auth=auth)
        assert server.sent == []
        assert server.connected == []

    def test_each_hop_is_recorded_without_the_credential(self, server, store) -> None:
        from medialake_node_core import call_recorder

        server.on("api.dp.la", (200, {"content-type": "application/json"}, b'{"count":1}'))
        auth = store.require("dplaIntegration").as_query("api_key")
        call_recorder.start()
        try:
            _client(server, store).get("https://api.dp.la/v2/items", params={"q": "Ada"}, auth=auth)
        finally:
            doc = call_recorder.stop()
        assert server.sent, "nothing was sent"
        (call,) = doc["calls"]
        assert call["kind"] == "http" and call["status"] == 200
        assert call["target"] == "https://api.dp.la/v2/items?q=Ada"
        assert call["response"]["body"] == {"count": 1}
        assert KEY not in json.dumps(doc)

    def test_query_credential_is_added_per_hop_and_removed_from_the_result(
        self, server, store
    ) -> None:
        auth = store.require("dplaIntegration").as_query("api_key")
        result = _client(server, store).get(
            "https://api.dp.la/v2/items", params={"q": "Ada"}, auth=auth
        )
        sent = urllib.parse.parse_qs(urllib.parse.urlsplit(server.sent[0]["path"]).query)
        assert sent["api_key"] == [KEY]
        assert sent["q"] == ["Ada"]
        assert KEY not in result.url
        assert "api_key" not in result.url

    def test_cross_origin_redirect_drops_a_header_credential(self, server, store) -> None:
        server.on("api.europeana.eu", (302, {"location": "https://cdn.example/obj"}, b""))
        auth = store.require("europeanaIntegration").as_header("X-Api-Key")
        result = _client(server, store).get("https://api.europeana.eu/x", auth=auth)
        assert result.ok
        assert server.sent[1]["host"] == "cdn.example"
        assert "X-Api-Key" not in server.sent[1]["headers"]
        assert KEY not in json.dumps(server.sent[1])

    def test_same_origin_redirect_keeps_the_credential(self, server, store) -> None:
        server.on("api.europeana.eu", (301, {"location": "/moved"}, b""), (200, {}, b"{}"))
        auth = store.require("europeanaIntegration").as_header("X-Api-Key")
        _client(server, store).get("https://api.europeana.eu/x", auth=auth)
        assert server.sent[1]["headers"]["X-Api-Key"] == KEY

    def test_echoed_query_key_on_a_cross_origin_redirect_is_not_forwarded(
        self, server, store
    ) -> None:
        server.on("api.dp.la", (302, {"location": f"https://cdn.example/o?api_key={KEY}&x=1"}, b""))
        auth = store.require("dplaIntegration").as_query("api_key")
        _client(server, store).get("https://api.dp.la/v2/items", auth=auth)
        assert server.sent[1]["host"] == "cdn.example"
        assert KEY not in json.dumps(server.sent[1])

    def test_key_echoed_under_another_name_on_a_redirect_is_refused(self, server, store) -> None:
        server.on("api.dp.la", (302, {"location": f"https://cdn.example/o?token={KEY}"}, b""))
        auth = store.require("dplaIntegration").as_query("api_key")
        with pytest.raises(FetchRefusedError, match="outside auth"):
            _client(server, store).get("https://api.dp.la/v2/items", auth=auth)
        assert len(server.sent) == 1

    @pytest.mark.parametrize("where", ["headers", "params"])
    def test_a_key_placed_outside_auth_is_refused(self, server, store, where) -> None:
        red = redaction.activate()
        try:
            cred = store.require("europeanaIntegration")
            kwargs = {where: {"X-Api-Key" if where == "headers" else "wskey": cred.secret}}
            with pytest.raises(FetchRefusedError, match="outside auth"):
                _client(server, store).get("https://api.europeana.eu/x", **kwargs)
        finally:
            redaction.deactivate()
        assert red is not None
        assert server.sent == []

    def test_messages_name_the_host_never_the_url(self, server, store) -> None:
        server.on("api.dp.la", (503, {}, b""))
        auth = store.require("dplaIntegration").as_query("api_key")
        with pytest.raises(TransientFetchError) as info:
            _client(server, store).get("https://api.dp.la/v2/items", auth=auth)
        assert "api.dp.la" in str(info.value)
        assert KEY not in str(info.value)


class TestRotation:
    def test_rejected_key_is_refreshed_and_retried_once_when_rotated(
        self, server, store, secrets
    ) -> None:
        server.on("api.europeana.eu", (401, {}, b""), (200, {}, b"{}"))
        auth = store.require("europeanaIntegration").as_header("X-Api-Key")
        secrets.value, secrets.version = ROTATED, "v2"
        result = _client(server, store).get("https://api.europeana.eu/x", auth=auth)
        assert result.ok
        assert [s["headers"]["X-Api-Key"] for s in server.sent] == [KEY, ROTATED]
        assert store.used[0]["version_id"] == "v2"

    def test_an_old_auth_uses_the_rotated_value_once_it_is_known(
        self, server, store, secrets
    ) -> None:
        server.on("api.europeana.eu", (401, {}, b""), (200, {}, b"{}"), (200, {}, b"{}"))
        auth = store.require("europeanaIntegration").as_header("X-Api-Key")
        secrets.value, secrets.version = ROTATED, "v2"
        client = _client(server, store)
        client.get("https://api.europeana.eu/a", auth=auth)  # finds the rotation
        client.get("https://api.europeana.eu/b", auth=auth)  # same, stale Auth object
        assert [s["headers"]["X-Api-Key"] for s in server.sent] == [KEY, ROTATED, ROTATED]

    def test_rejected_key_with_no_new_version_is_returned(self, server, store) -> None:
        server.on("api.europeana.eu", (403, {}, b""))
        auth = store.require("europeanaIntegration").as_header("X-Api-Key")
        assert _client(server, store).get("https://api.europeana.eu/x", auth=auth).status == 403
        assert len(server.sent) == 1

    def test_a_401_from_a_host_the_key_was_not_sent_to_does_not_refresh(
        self, server, store, secrets
    ) -> None:
        server.on("api.europeana.eu", (302, {"location": "https://cdn.example/o"}, b""))
        server.on("cdn.example", (401, {}, b""))
        auth = store.require("europeanaIntegration").as_header("X-Api-Key")
        secrets.version = "v2"
        assert _client(server, store).get("https://api.europeana.eu/x", auth=auth).status == 401
        assert len(server.sent) == 2
