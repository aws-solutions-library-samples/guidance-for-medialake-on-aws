"""The permissions service asks the Schema API whether a namespace exists, and fails closed.

``infra.namespace_lookup`` replaced a direct read of the Schema service's table with a
SigV4-signed ``GET /schemas/blocks/by-namespace/{ns}`` through the shared ``HttpClient``
(AGENTS.md backend rule 10). These pin the contract a reviewer cannot see from the
domain tests: the path and headers sent, the timeout, and that only a 2xx means "exists"
while a 404 means "does not" and every other outcome refuses the grant.
"""

from __future__ import annotations

import pytest
from infra import namespace_lookup as lookup

from shared_utilities.http_client import HttpResponse
from shared_utilities.http_exceptions import (
    HttpNotFoundError,
    HttpServerError,
    HttpTimeoutError,
    HttpUnauthorizedError,
)

_BASE = "https://abc123.execute-api.us-east-1.amazonaws.com/v1"


class _FakeClient:
    """Records each GET and answers from a script."""

    def __init__(self, answer):
        self.answer = answer
        self.calls: list[dict] = []

    def get(self, path, *, headers=None, timeout=None, **_kwargs):
        self.calls.append({"path": path, "headers": headers, "timeout": timeout})
        if isinstance(self.answer, Exception):
            raise self.answer
        return HttpResponse(
            status_code=self.answer, headers={}, body="{}", elapsed_ms=1.0, attempts=1
        )

    def close(self):
        pass


@pytest.fixture
def client(monkeypatch):
    """A configured lookup whose transport is a fake and whose signer is inert."""
    monkeypatch.setenv("PLATFORM_API_BASE_URL", _BASE)
    from shared_utilities import service_urls

    monkeypatch.setattr(service_urls, "_resolved_base_url", "", raising=False)
    fake = _FakeClient(200)
    monkeypatch.setattr(lookup, "_get_client", lambda: fake)
    monkeypatch.setattr(
        lookup,
        "_sign",
        lambda url, tenant_id: {
            "X-Source-Service": lookup.SOURCE_SERVICE,
            "X-Tenant-ID": tenant_id,
            "Authorization": "AWS4-HMAC-SHA256 signed",
            "X-Signed-Url": url,
        },
    )
    return fake


class TestTheRequest:
    def test_it_gets_the_by_namespace_route_for_the_namespace(self, client):
        assert lookup.namespace_exists("t-1", "descriptive.base") is True
        call = client.calls[0]
        assert call["path"] == "/schemas/blocks/by-namespace/descriptive.base"
        assert (
            call["headers"]["X-Signed-Url"]
            == f"{_BASE}/schemas/blocks/by-namespace/descriptive.base"
        )

    def test_it_names_itself_and_the_tenant_inside_the_signed_headers(self, client):
        lookup.namespace_exists("t-1", "descriptive.base")
        headers = client.calls[0]["headers"]
        assert headers["X-Source-Service"] == "permission-service"
        assert headers["X-Tenant-ID"] == "t-1"
        assert headers["Authorization"].startswith("AWS4-HMAC-SHA256")

    def test_the_timeout_is_eight_seconds(self, client):
        lookup.namespace_exists("t-1", "descriptive.base")
        assert client.calls[0]["timeout"] == 8

    def test_a_namespace_is_path_escaped(self, client):
        lookup.namespace_exists("t-1", "acme/../x")
        assert client.calls[0]["path"] == "/schemas/blocks/by-namespace/acme%2F..%2Fx"

    def test_each_distinct_name_is_asked_once(self, client):
        found = lookup.existing_namespaces("t-1", {"b.two", "a.one"})
        assert found == {"a.one", "b.two"}
        assert [c["path"].rsplit("/", 1)[1] for c in client.calls] == ["a.one", "b.two"]


class TestTheVerdict:
    def test_a_404_means_the_namespace_does_not_exist(self, client):
        client.answer = HttpNotFoundError("no block")
        assert lookup.namespace_exists("t-1", "ghost.block") is False

    @pytest.mark.parametrize(
        "failure",
        [
            HttpServerError("boom"),
            HttpTimeoutError("slow"),
            HttpUnauthorizedError("denied"),
            RuntimeError("no credentials"),
        ],
    )
    def test_every_other_failure_fails_closed(self, client, failure):
        client.answer = failure
        assert lookup.namespace_exists("t-1", "descriptive.base") is False

    def test_a_non_2xx_that_did_not_raise_still_fails_closed(self, client):
        client.answer = 304
        assert lookup.namespace_exists("t-1", "descriptive.base") is False

    def test_an_unconfigured_base_url_fails_closed(self, monkeypatch):
        monkeypatch.setattr(lookup, "_get_client", lambda: None)
        assert lookup.namespace_exists("t-1", "descriptive.base") is False
        assert lookup.existing_namespaces("t-1", {"descriptive.base"}) == set()


class TestNoTableAccess:
    def test_the_module_no_longer_reads_the_schema_table(self):
        """The table name env var and the boto3 resource are gone, not merely unused."""
        assert not hasattr(lookup, "SCHEMA_TABLE_NAME_ENV")
        assert not hasattr(lookup, "_get_schema_table")
