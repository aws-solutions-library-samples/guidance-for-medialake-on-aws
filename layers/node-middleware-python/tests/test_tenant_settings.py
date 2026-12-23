"""Tenant settings reader (wire contract C2): a failed read fails the step, no default."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from medialake_node_core import service_urls
from medialake_node_core.errors import NodeContractError, NodePermanentError
from medialake_node_core.service_errors import ServiceDeniedError, ServiceFailedError
from medialake_node_core.tenant_settings import (
    PipelineLimits,
    read_pipeline_limits,
    read_tenant_settings,
)


@pytest.fixture(autouse=True)
def _base_url(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.com/v1")
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


def _http(status: int, body=None) -> MagicMock:
    http = MagicMock()
    http.get.return_value = MagicMock(status_code=status, json=MagicMock(return_value=body))
    return http


_OK = {
    "data": {
        "tenantId": "t-1",
        "pipelines": {"maxItemsPerStateChange": 100, "maxNotificationRecipients": 50},
    }
}


def test_the_limits_are_read_from_the_tenant_settings_route():
    http = _http(200, _OK)
    assert read_pipeline_limits(http, "t-1") == PipelineLimits(100, 50)
    http.get.assert_called_once_with("https://api.example.com/v1/tenants/t-1/settings")


def test_the_whole_settings_object_is_returned_by_the_plain_reader():
    assert read_tenant_settings(_http(200, _OK), "t-1")["tenantId"] == "t-1"


def test_the_tenant_id_is_url_quoted():
    http = _http(200, _OK)
    read_pipeline_limits(http, "a/b")
    assert http.get.call_args.args[0].endswith("/tenants/a%2Fb/settings")


def test_a_refusal_fails_with_its_status_and_code():
    body = {"error": {"code": "FORBIDDEN", "message": "no"}}
    with pytest.raises(ServiceDeniedError) as excinfo:
        read_pipeline_limits(_http(403, body), "t-1")
    assert (excinfo.value.status_code, excinfo.value.code) == (403, "FORBIDDEN")


def test_a_server_failure_is_a_failed_step_not_a_default():
    with pytest.raises(ServiceFailedError):
        read_pipeline_limits(_http(500, {}), "t-1")


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"pipelines": {"maxItemsPerStateChange": 100}},
        {"pipelines": {"maxItemsPerStateChange": 0, "maxNotificationRecipients": 50}},
        {"pipelines": {"maxItemsPerStateChange": "100", "maxNotificationRecipients": 50}},
        {"pipelines": {"maxItemsPerStateChange": True, "maxNotificationRecipients": 50}},
    ],
)
def test_a_missing_or_bad_limit_fails_the_step(data):
    with pytest.raises(NodeContractError):
        read_pipeline_limits(_http(200, {"data": data}), "t-1")


def test_a_missing_client_or_tenant_fails_the_step():
    with pytest.raises(NodePermanentError):
        read_pipeline_limits(None, "t-1")
    with pytest.raises(NodePermanentError):
        read_pipeline_limits(_http(200, _OK), "")
