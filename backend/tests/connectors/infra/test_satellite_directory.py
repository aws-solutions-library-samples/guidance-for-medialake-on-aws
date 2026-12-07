"""The connectors domain reads satellites from the config API, never the config table."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from connectors.infra import satellite_directory

PRIMARY = {"type": "primary", "region": "us-east-1", "status": "active"}


def _sat(account: str, status: str = "active", **extra) -> dict:
    return {
        "satelliteId": f"sat-{account}",
        "accountId": account,
        "region": "eu-west-1",
        "type": "cross-account-cross-region",
        "status": status,
        **extra,
    }


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example/v1")
    with (
        patch.object(satellite_directory, "base_url_configured", return_value=True),
        patch.object(satellite_directory, "_signed_get") as signed_get,
    ):
        yield signed_get


def test_lists_the_tenants_satellites_without_the_primary_entry(api):
    api.return_value = {"data": [PRIMARY, _sat("111"), _sat("222", "decommissioning")]}
    assert [s["accountId"] for s in satellite_directory.list_satellites("t1")] == ["111", "222"]
    url, tenant = api.call_args.args
    assert url.endswith("/config/settings/regions")
    assert tenant == "t1"


def test_active_satellites_drop_the_inactive_ones(api):
    api.return_value = {"data": [PRIMARY, _sat("111"), _sat("222", "decommissioning")]}
    assert [s["accountId"] for s in satellite_directory.active_satellites("t1")] == ["111"]


def test_satellite_for_account_honours_active_only(api):
    api.return_value = {"data": [_sat("222", "decommissioning")]}
    assert satellite_directory.satellite_for_account("t1", "222") is None
    found = satellite_directory.satellite_for_account("t1", "222", active_only=False)
    assert found["satelliteId"] == "sat-222"


@pytest.mark.parametrize("body", [None, {}, {"data": {"unexpected": True}}, {"data": "x"}])
def test_a_failed_or_malformed_read_is_no_satellites(api, body):
    api.return_value = body
    assert satellite_directory.list_satellites("t1") == []
    assert satellite_directory.satellite_for_account("t1", "111") is None


def test_no_call_without_a_tenant_or_a_base_url():
    with patch.object(satellite_directory, "_signed_get") as signed_get:
        with patch.object(satellite_directory, "base_url_configured", return_value=False):
            assert satellite_directory.list_satellites("t1") == []
        with patch.object(satellite_directory, "base_url_configured", return_value=True):
            assert satellite_directory.list_satellites("") == []
        signed_get.assert_not_called()


def test_signed_get_identifies_the_service_and_tenant():
    captured = {}

    class _Resp:
        status = 200

        def read(self):
            return b'{"data": []}'

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout):
        captured["headers"] = {k.lower(): v for k, v in request.headers.items()}
        captured["timeout"] = timeout
        return _Resp()

    with (
        patch("botocore.session.Session.get_credentials") as creds,
        patch.object(satellite_directory.urllib.request, "urlopen", fake_urlopen),
    ):
        creds.return_value.get_frozen_credentials.return_value = type(
            "C", (), {"access_key": "AKID", "secret_key": "S", "token": None}
        )()
        assert satellite_directory._signed_get("https://api.example/v1/config/x", "t1") == {
            "data": []
        }
    assert captured["headers"]["x-source-service"] == "connectors-service"
    assert captured["headers"]["x-tenant-id"] == "t1"
    assert "authorization" in captured["headers"]
    assert captured["timeout"] == satellite_directory._TIMEOUT_SECONDS


def test_the_connectors_domain_never_reads_the_config_table():
    root = Path(satellite_directory.__file__).resolve().parents[1]
    offenders = [
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if "CONFIG_TABLE" in (text := p.read_text())
        or "SATELLITE#" in text
        or "satellite_repository" in text
    ]
    assert offenders == []
