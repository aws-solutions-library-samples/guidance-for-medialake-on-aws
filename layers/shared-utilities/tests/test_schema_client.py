"""shared_utilities.schema_client — one signed, cached client for the schema catalog reads.

What the tests pin:

* the three reads hit the documented routes and return ``data``;
* a 404 is ``None`` (an answer), every other failure is ``SchemaUnavailableError`` (503),
  including a 200 without the ``{data: {...}}`` envelope;
* the signed headers carry ``X-Source-Service`` and ``X-Tenant-ID``;
* namespace reads are held for the TTL and re-read after it; failures are not cached;
* an artifact body is memoised by content hash, and a status change on the same hash
  comes through after the TTL;
* request-path reads get >= 8 s, worker reads >= 15 s with the same request retried.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from shared_utilities.http_exceptions import HttpNotFoundError, HttpServerError, HttpTimeoutError
from shared_utilities.schema_client import (
    REQUEST_TIMEOUT_SECONDS,
    WORKER_TIMEOUT_SECONDS,
    SchemaClient,
    SchemaUnavailableError,
)

TENANT = "t-1"


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _response(body):
    resp = MagicMock()
    resp.json.return_value = body
    return resp


def _artifact_body(status: str = "active", content_hash: str = "h-1") -> dict:
    return {
        "data": {
            "blockId": "blk-1",
            "namespace": "acme.editorial",
            "major": 2,
            "compiledSchema": {"type": "object", "properties": {"title": {"type": "string"}}},
            "contentHash": content_hash,
            "resolvedVersion": "2",
            "schemaStatus": status,
            "fields": [{"name": "title", "displayName": "Title"}],
        }
    }


def _client(http, clock=None, **kwargs) -> SchemaClient:
    return SchemaClient(
        source_service="asset-service", http_client=http, clock=clock or _Clock(), **kwargs
    )


class TestRoutes:
    def test_the_artifact_read(self):
        http = MagicMock()
        http.get.return_value = _response(_artifact_body())
        artifact = _client(http).block_artifact(TENANT, "blk-1", 2)
        assert http.get.call_args.args[0] == "/schemas/blocks/blk-1/versions/2/artifact"
        assert artifact.block_id == "blk-1"
        assert artifact.major == 2
        assert artifact.content_hash == "h-1"
        assert artifact.schema_status == "active"
        assert artifact.fields == ({"name": "title", "displayName": "Title"},)

    def test_the_namespace_config_read(self):
        http = MagicMock()
        http.get.return_value = _response({"data": {"blockId": "blk-1", "activeMajor": 1}})
        data = _client(http).namespace_config(TENANT, "acme.editorial")
        assert http.get.call_args.args[0] == "/schemas/blocks/by-namespace/acme.editorial/config"
        assert data == {"blockId": "blk-1", "activeMajor": 1}

    def test_the_block_by_namespace_read(self):
        http = MagicMock()
        http.get.return_value = _response({"data": {"blockId": "blk-1"}})
        data = _client(http).block_by_namespace(TENANT, "acme.editorial")
        assert http.get.call_args.args[0] == "/schemas/blocks/by-namespace/acme.editorial"
        assert data == {"blockId": "blk-1"}

    def test_a_namespace_is_quoted_into_the_path(self):
        http = MagicMock()
        http.get.return_value = _response({"data": {}})
        _client(http).block_by_namespace(TENANT, "a/b")
        assert http.get.call_args.args[0] == "/schemas/blocks/by-namespace/a%2Fb"

    def test_the_identity_headers_are_sent(self):
        http = MagicMock()
        http.get.return_value = _response({"data": {}})
        _client(http).namespace_config(TENANT, "ns")
        headers = http.get.call_args.kwargs["headers"]
        assert headers["X-Source-Service"] == "asset-service"
        assert headers["X-Tenant-ID"] == TENANT

    def test_a_signer_signs_the_full_url(self, monkeypatch):
        import shared_utilities.schema_client as module

        monkeypatch.setattr(module, "get_base_url", lambda: "https://api.example/v1")
        http = MagicMock()
        http.get.return_value = _response({"data": {}})
        signer = MagicMock(return_value={"Authorization": "AWS4-HMAC-SHA256 ..."})
        _client(http, signer=signer).namespace_config(TENANT, "ns")
        signer.assert_called_once_with(
            "https://api.example/v1/schemas/blocks/by-namespace/ns/config", TENANT
        )
        assert http.get.call_args.kwargs["headers"] == {"Authorization": "AWS4-HMAC-SHA256 ..."}


class TestAnswers:
    def test_a_404_is_none(self):
        http = MagicMock()
        http.get.side_effect = HttpNotFoundError(message="nope")
        assert _client(http).namespace_config(TENANT, "ns") is None
        assert _client(http).block_artifact(TENANT, "blk-1", 1) is None

    @pytest.mark.parametrize(
        "exc",
        [HttpTimeoutError(message="slow"), HttpServerError(message="5xx"), RuntimeError("bug")],
    )
    def test_any_other_failure_is_unavailable(self, exc):
        http = MagicMock()
        http.get.side_effect = exc
        with pytest.raises(SchemaUnavailableError) as raised:
            _client(http).namespace_config(TENANT, "ns")
        assert raised.value.status_code == 503

    @pytest.mark.parametrize("body", [{}, {"items": []}, {"data": []}, {"data": None}, [], "text"])
    def test_an_unreadable_200_raises(self, body):
        http = MagicMock()
        http.get.return_value = _response(body)
        with pytest.raises(SchemaUnavailableError):
            _client(http).namespace_config(TENANT, "ns")

    def test_a_non_json_200_raises(self):
        http = MagicMock()
        resp = MagicMock()
        resp.json.side_effect = ValueError("not json")
        http.get.return_value = resp
        with pytest.raises(SchemaUnavailableError):
            _client(http).block_by_namespace(TENANT, "ns")

    def test_an_artifact_without_a_compiled_schema_raises(self):
        http = MagicMock()
        http.get.return_value = _response({"data": {"contentHash": "h"}})
        with pytest.raises(SchemaUnavailableError):
            _client(http).block_artifact(TENANT, "blk-1", 1)

    def test_no_base_url_is_unavailable(self, monkeypatch):
        import shared_utilities.schema_client as module

        monkeypatch.setattr(module, "base_url_configured", lambda: False)
        with pytest.raises(SchemaUnavailableError):
            SchemaClient(source_service="asset-service").namespace_config(TENANT, "ns")


class TestCaches:
    def test_namespace_config_is_held_for_the_ttl(self):
        clock = _Clock()
        http = MagicMock()
        http.get.return_value = _response({"data": {"blockId": "blk-1"}})
        client = _client(http, clock)
        client.namespace_config(TENANT, "ns")
        clock.now += 59
        client.namespace_config(TENANT, "ns")
        assert http.get.call_count == 1
        clock.now += 2
        client.namespace_config(TENANT, "ns")
        assert http.get.call_count == 2

    def test_tenants_do_not_share_an_answer(self):
        http = MagicMock()
        http.get.return_value = _response({"data": {}})
        client = _client(http)
        client.namespace_config("t-1", "ns")
        client.namespace_config("t-2", "ns")
        assert http.get.call_count == 2

    def test_a_404_and_a_failure_are_not_cached(self):
        http = MagicMock()
        http.get.side_effect = HttpNotFoundError(message="nope")
        client = _client(http)
        assert client.namespace_config(TENANT, "ns") is None
        assert client.block_by_namespace(TENANT, "ns") is None
        assert client.namespace_config(TENANT, "ns") is None
        assert http.get.call_count == 3

        # A block published after the 404 is visible to the very next read.
        http.get.side_effect = None
        http.get.return_value = _response({"data": {"blockId": "b"}})
        assert client.namespace_config(TENANT, "ns") == {"blockId": "b"}
        assert client.namespace_config(TENANT, "ns") == {"blockId": "b"}
        assert http.get.call_count == 4

        http.get.side_effect = HttpTimeoutError(message="slow")
        for _ in range(2):
            with pytest.raises(SchemaUnavailableError):
                client.namespace_config(TENANT, "other")
        assert http.get.call_count == 6

    def test_an_artifact_body_is_memoised_by_content_hash(self):
        clock = _Clock()
        http = MagicMock()
        http.get.return_value = _response(_artifact_body())
        client = _client(http, clock)
        first = client.block_artifact("t-1", "blk-1", 2)
        second = client.block_artifact("t-2", "blk-1", 2)
        assert http.get.call_count == 2  # per tenant
        assert second.compiled_schema is first.compiled_schema

    def test_a_status_change_on_the_same_hash_arrives_after_the_ttl(self):
        clock = _Clock()
        http = MagicMock()
        http.get.return_value = _response(_artifact_body("active"))
        client = _client(http, clock)
        assert client.block_artifact(TENANT, "blk-1", 2).schema_status == "active"
        http.get.return_value = _response(_artifact_body("deprecated"))
        assert client.block_artifact(TENANT, "blk-1", 2).schema_status == "active"
        clock.now += 61
        refreshed = client.block_artifact(TENANT, "blk-1", 2)
        assert refreshed.schema_status == "deprecated"
        assert refreshed.content_hash == "h-1"


class TestBudgets:
    def test_a_request_path_read_gets_at_least_eight_seconds(self):
        assert REQUEST_TIMEOUT_SECONDS >= 8
        http = MagicMock()
        http.get.return_value = _response({"data": {}})
        _client(http).namespace_config(TENANT, "ns")
        assert http.get.call_args.kwargs["timeout"] >= 8

    def test_a_worker_read_gets_fifteen_seconds_and_retries_the_same_request(self, monkeypatch):
        import shared_utilities.schema_client as module

        assert WORKER_TIMEOUT_SECONDS >= 15
        monkeypatch.setattr(module, "base_url_configured", lambda: True)
        monkeypatch.setattr(module, "get_base_url", lambda: "https://api.example/v1")
        worker = SchemaClient.for_worker(
            source_service="indexes-service", signer=lambda url, tenant: {}
        )
        http = worker._client()
        assert http._config.timeout_seconds >= 15
        assert http._config.retry_policy.max_attempts >= 2
        assert "GET" in http._config.retry_policy.retryable_methods
        assert http._config.propagate_context is False


class TestListMappings:
    """The content-index reconciler's catalog read: every page, and never a short catalog."""

    @staticmethod
    def _page(items, cursor=None):
        return _response(
            {
                "data": {
                    "items": items,
                    "pagination": {"nextCursor": cursor, "hasMore": cursor is not None},
                }
            }
        )

    def test_pages_to_the_end_with_the_cursor_and_kinds(self):
        http = MagicMock()
        http.get.side_effect = [
            self._page([{"namespace": "custom.a"}], cursor="c-2"),
            self._page([{"namespace": "custom.b"}]),
        ]
        items = _client(http).list_mappings(TENANT, kinds=("asset", "segment"))
        assert [item["namespace"] for item in items] == ["custom.a", "custom.b"]
        first, second = (call.args[0] for call in http.get.call_args_list)
        assert first.startswith("/schemas/mappings?") or "/schemas/mappings?" in first
        assert "kind=asset" in first and "kind=segment" in first and "cursor" not in first
        assert "cursor=c-2" in second

    @pytest.mark.parametrize(
        "body", [{"data": {"pagination": {}}}, {"data": {"items": {"a": 1}}}, {"items": []}]
    )
    def test_a_200_without_an_items_list_is_unavailable_not_empty(self, body):
        http = MagicMock()
        http.get.return_value = _response(body)
        with pytest.raises(SchemaUnavailableError):
            _client(http).list_mappings(TENANT)

    def test_a_failed_page_is_unavailable(self):
        http = MagicMock()
        http.get.side_effect = [
            self._page([{"namespace": "custom.a"}], cursor="c-2"),
            HttpServerError("boom"),
        ]
        with pytest.raises(SchemaUnavailableError):
            _client(http).list_mappings(TENANT)


class TestListBlocks:
    @staticmethod
    def _page(items, cursor=None):
        return _response(
            {
                "data": {
                    "items": items,
                    "pagination": {"nextCursor": cursor, "hasMore": cursor is not None},
                }
            }
        )

    def test_pages_to_the_end_with_scope_and_status(self):
        http = MagicMock()
        http.get.side_effect = [
            self._page([{"blockId": "blk-1"}], cursor="c-2"),
            self._page([{"blockId": "blk-2"}]),
        ]
        items = _client(http).list_blocks(TENANT, scope="representation", status="active")
        assert [item["blockId"] for item in items] == ["blk-1", "blk-2"]
        first, second = (call.args[0] for call in http.get.call_args_list)
        assert first.startswith("/schemas/blocks?")
        assert "scope=representation" in first and "status=active" in first
        assert "cursor" not in first
        assert "cursor=c-2" in second

    @pytest.mark.parametrize("body", [{"data": {"pagination": {}}}, {"data": {"items": {"a": 1}}}])
    def test_a_200_without_an_items_list_is_unavailable_not_empty(self, body):
        http = MagicMock()
        http.get.return_value = _response(body)
        with pytest.raises(SchemaUnavailableError):
            _client(http).list_blocks(TENANT)

    def test_a_failed_page_is_unavailable(self):
        http = MagicMock()
        http.get.side_effect = HttpServerError("boom")
        with pytest.raises(SchemaUnavailableError):
            _client(http).list_blocks(TENANT)
