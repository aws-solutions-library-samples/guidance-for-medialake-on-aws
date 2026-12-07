"""http-request (1.3.1) against the REAL external client.

Only the socket is faked (``connection_factory``), so these tests check the bytes on
the wire, the SSRF refusals and the retry policy the node actually gets.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from handler import RETURNED_HEADERS, build_request, idempotency_key, parse_body
from handler import handler as handler_fn
from medialake_node_core.external_http import ExternalHttp, FetchRefusedError
from node_middleware import NodeContext, NodeInput, NodeThrottledError


class _Resp:
    def __init__(self, status: int, body: bytes, headers: list[tuple[str, str]]) -> None:
        self.status = status
        self._body = body
        self._headers = headers

    def getheaders(self) -> list[tuple[str, str]]:
        return self._headers

    def read(self, n: int = -1) -> bytes:
        if n < 0:
            n = len(self._body)
        chunk, self._body = self._body[:n], self._body[n:]
        return chunk


class Server:
    """Answers each request with the next queued (status, body, headers)."""

    def __init__(self, *answers: tuple[int, Any, dict[str, str]]) -> None:
        self.answers = list(answers)
        self.requests: list[dict[str, Any]] = []

    def factory(self, host: str, address: str, port: int, timeout: float) -> Any:
        server = self

        class _Conn:
            def request(self, method, path, body=None, headers=None):
                server.requests.append(
                    {
                        "method": method,
                        "host": host,
                        "path": path,
                        "body": body,
                        "headers": dict(headers or {}),
                    }
                )

            def getresponse(self):
                status, body, headers = (
                    server.answers.pop(0) if len(server.answers) > 1 else server.answers[0]
                )
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                return _Resp(status, raw, list(headers.items()))

            def close(self):
                pass

        return _Conn()


JSON = {"Content-Type": "application/json"}


def _run(config: dict[str, Any], server: Server, *, resolve: str = "93.184.216.34") -> Any:
    ctx = NodeContext(
        pipeline_id="p-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="http-request",
        version="1.0.0",
        execution_id="exec-1",
        instance_id="n_http",
        config=config,
        logger=logging.getLogger("http-request-test"),
        external_http=ExternalHttp(
            resolver=lambda host, port: [resolve],
            connection_factory=server.factory,
            sleep=lambda s: None,
            max_retries=2,
        ),
    )
    return handler_fn.__wrapped__(ctx, NodeInput(data={}))


class TestSuccess:
    def test_get_returns_parsed_json_and_allowlisted_headers(self) -> None:
        server = Server(
            (
                200,
                {"items": [1, 2]},
                {**JSON, "Set-Cookie": "sid=secret", "ETag": '"v1"', "X-Internal": "x"},
            )
        )
        out = _run(
            {"method": "GET", "url": "https://api.example.com/v1/items", "query": {"q": "a b"}},
            server,
        )
        assert out.routing_key == "success"
        assert out.data["body"] == {"items": [1, 2]}
        assert out.data["headers"] == {"content-type": "application/json", "etag": '"v1"'}
        assert server.requests[0]["path"] == "/v1/items?q=a+b"
        assert "Idempotency-Key" not in server.requests[0]["headers"]

    def test_post_sends_json_with_a_stable_idempotency_key(self) -> None:
        server = Server((201, b"", {}))
        config = {"method": "POST", "url": "https://api.example.com/jobs", "body": {"id": 7}}
        out = _run(config, server)
        sent = server.requests[0]
        assert json.loads(sent["body"]) == {"id": 7}
        assert sent["headers"]["Content-Type"] == "application/json"
        assert sent["headers"]["Idempotency-Key"] == out_key()
        assert out.data["body"] is None and out.data["ok"] is True


def out_key() -> str:
    class C:
        execution_id, instance_id, chunk_index = "exec-1", "n_http", None

    return idempotency_key(C())


class TestErrors:
    def test_4xx_fails_by_default(self) -> None:
        with pytest.raises(ValueError, match="HTTP 404"):
            _run({"url": "https://api.example.com/x"}, Server((404, {"e": 1}, JSON)))

    def test_4xx_routes_when_fail_on_error_is_off(self) -> None:
        out = _run(
            {"url": "https://api.example.com/x", "failOnError": False}, Server((404, b"<html>", {}))
        )
        assert out.routing_key == "client_error"
        assert out.data["body"] == "<html>"

    def test_get_5xx_is_retried_then_routes(self) -> None:
        server = Server((503, b"", {}), (503, b"", {}), (500, b"", {}))
        out = _run({"url": "https://api.example.com/x", "failOnError": False}, server)
        assert out.routing_key == "server_error"
        assert len(server.requests) == 3

    def test_post_5xx_is_not_retried(self) -> None:
        server = Server((500, b"", {}))
        with pytest.raises(ConnectionError, match="HTTP 500"):
            _run({"method": "POST", "url": "https://api.example.com/x", "body": {"a": 1}}, server)
        assert len(server.requests) == 1

    def test_persistent_429_is_throttling(self) -> None:
        with pytest.raises(NodeThrottledError):
            _run({"url": "https://api.example.com/x"}, Server((429, b"", {"Retry-After": "0"})))

    def test_json_mode_refuses_a_non_json_success(self) -> None:
        with pytest.raises(ValueError, match="not JSON"):
            _run(
                {"url": "https://api.example.com/x", "responseType": "json"},
                Server((200, b"ok", {})),
            )

    def test_response_over_the_ceiling_fails(self) -> None:
        big = (200, b"x" * 3000, {"Content-Length": "3000"})
        with pytest.raises(FetchRefusedError):
            _run({"url": "https://api.example.com/x", "maxResponseKB": 1}, Server(big))


class TestRefusals:
    @pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "::1"])
    def test_private_addresses_are_refused_before_sending(self, address: str) -> None:
        server = Server((200, {}, JSON))
        with pytest.raises(FetchRefusedError):
            _run({"url": "https://internal.example.com/"}, server, resolve=address)
        assert server.requests == []

    @pytest.mark.parametrize(
        ("config", "match"),
        [
            ({"url": "http://api.example.com/"}, "https://"),
            ({"url": "https://a.example.com/", "method": "TRACE"}, "method"),
            (
                {"url": "https://a.example.com/", "method": "GET", "body": {"a": 1}},
                "does not send a body",
            ),
            ({"url": "https://a.example.com/", "headers": ["x"]}, "key/value"),
            ({"url": "https://a.example.com/", "maxResponseKB": 0}, "maxResponseKB"),
        ],
    )
    def test_bad_configuration(self, config: dict[str, Any], match: str) -> None:
        with pytest.raises(ValueError, match=match):
            _run(config, Server((200, {}, JSON)))


def test_reserved_headers_are_dropped_and_a_caller_key_is_kept() -> None:
    req = build_request(
        {
            "method": "PUT",
            "url": "https://a.example.com/",
            "headers": {"Host": "evil", "Idempotency-Key": "mine", "X-A": 1},
            "body": "plain",
        },
        "req_x",
    )
    assert req["headers"] == {
        "Idempotency-Key": "mine",
        "X-A": "1",
        "Content-Type": "text/plain; charset=utf-8",
    }
    assert req["body"] == b"plain"


def test_parse_body_modes() -> None:
    assert parse_body(b'{"a":1}', "application/json; charset=utf-8", "auto") == {"a": 1}
    assert parse_body(b'{"a":1}', "text/plain", "auto") == '{"a":1}'
    assert parse_body(b'{"a":1}', "text/plain", "json") == {"a": 1}
    assert parse_body(b"not json", "application/json", "auto") == "not json"
    assert "set-cookie" not in RETURNED_HEADERS
