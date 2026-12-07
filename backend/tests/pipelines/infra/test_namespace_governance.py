"""``namespace_write_mode`` — advisory read, every failure shape is ``None``."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from infra import namespace_governance as ng

TENANT = "t-1"


def _resp(status: int, body=None, *, bad_json: bool = False):
    def _json():
        if bad_json:
            raise ValueError("not json")
        return body

    return SimpleNamespace(status_code=status, json=_json)


@pytest.fixture(autouse=True)
def _base_url(monkeypatch):
    # get_base_url() caches for the container's life; reset around every test.
    from shared_utilities import service_urls

    monkeypatch.setattr(service_urls, "_resolved_base_url", "")
    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.test/v1")
    yield
    monkeypatch.setattr(service_urls, "_resolved_base_url", "")


def _with(resp_or_exc):
    if isinstance(resp_or_exc, Exception):
        return patch.object(ng, "signed_get", side_effect=resp_or_exc)
    return patch.object(ng, "signed_get", return_value=resp_or_exc)


class TestNamespaceWriteMode:
    def test_governed_mode_is_read_from_promotion_policy(self):
        body = {"data": {"promotionPolicy": {"writeMode": "review"}}}
        with _with(_resp(200, body)) as m:
            assert ng.namespace_write_mode(TENANT, "speech.diarization") == "review"
        url = m.call_args.args[0]
        assert url.endswith("/schemas/blocks/by-namespace/speech.diarization/config")
        assert m.call_args.kwargs["tenant_id"] == TENANT

    def test_namespace_is_url_quoted(self):
        with _with(_resp(404)) as m:
            ng.namespace_write_mode(TENANT, "a/b c")
        assert "/by-namespace/a%2Fb%20c/config" in m.call_args.args[0]

    def test_authoritative_404_is_direct(self):
        with _with(_resp(404)):
            assert ng.namespace_write_mode(TENANT, "x") == "direct"

    def test_missing_promotion_policy_is_direct(self):
        with _with(_resp(200, {"data": {}})):
            assert ng.namespace_write_mode(TENANT, "x") == "direct"

    @pytest.mark.parametrize(
        "resp",
        [
            _resp(500),
            _resp(403),
            _resp(200, {"data": "nope"}),
            _resp(200, {"data": {"promotionPolicy": "nope"}}),
            _resp(200, None, bad_json=True),
        ],
    )
    def test_every_other_shape_is_unknown(self, resp):
        with _with(resp):
            assert ng.namespace_write_mode(TENANT, "x") is None

    def test_network_failure_is_unknown(self):
        with _with(ConnectionError("boom")):
            assert ng.namespace_write_mode(TENANT, "x") is None

    def test_no_base_url_is_unknown_without_a_call(self, monkeypatch):
        from shared_utilities import service_urls

        monkeypatch.delenv("PLATFORM_API_BASE_URL", raising=False)
        monkeypatch.setattr(service_urls, "_resolved_base_url", "")
        with patch.object(ng, "signed_get", side_effect=AssertionError("no call")):
            assert ng.namespace_write_mode(TENANT, "x") is None
