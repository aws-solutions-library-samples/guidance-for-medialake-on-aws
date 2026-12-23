"""The phase 3 guards reader: documented defaults for absent keys, a raise on a wrong type.

``read_pipeline_limits`` (phase 2) is untouched and tested in ``test_tenant_settings.py``.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from medialake_node_core import service_urls
from medialake_node_core.errors import NodeContractError
from medialake_node_core.service_errors import ServiceDeniedError, ServiceFailedError
from medialake_node_core.tenant_settings import (
    GUARD_DEFAULTS,
    PipelineGuards,
    read_pipeline_guards,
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


_PHASE2 = {"maxItemsPerStateChange": 100, "maxNotificationRecipients": 50}


def _settings(**pipelines) -> dict:
    return {"data": {"tenantId": "t-1", "pipelines": {**_PHASE2, **pipelines}}}


def test_absent_keys_get_the_documented_defaults():
    guards = read_pipeline_guards(_http(200, _settings()), "t-1")
    assert guards == PipelineGuards(
        share_links_enabled=False,
        max_share_link_hours=168,
        max_generations_per_run=5,
        max_vision_items_per_step=100,
    )
    assert GUARD_DEFAULTS == {
        "shareLinksEnabled": False,
        "maxShareLinkHours": 168,
        "maxGenerationsPerRun": 5,
        "maxVisionItemsPerStep": 100,
    }


def test_present_keys_are_read_from_the_settings_route():
    http = _http(
        200,
        _settings(
            shareLinksEnabled=True,
            maxShareLinkHours=24,
            maxGenerationsPerRun=2,
            maxVisionItemsPerStep=8,
        ),
    )
    assert read_pipeline_guards(http, "t-1") == PipelineGuards(True, 24, 2, 8)
    http.get.assert_called_once_with("https://api.example.com/v1/tenants/t-1/settings")


def test_some_keys_present_and_some_absent():
    guards = read_pipeline_guards(_http(200, _settings(maxShareLinkHours=12)), "t-1")
    assert guards == PipelineGuards(False, 12, 5, 100)


def test_the_guards_are_frozen():
    guards = read_pipeline_guards(_http(200, _settings()), "t-1")
    with pytest.raises(AttributeError):
        guards.share_links_enabled = True  # type: ignore[misc]


@pytest.mark.parametrize(
    "pipelines",
    [
        {"shareLinksEnabled": "true"},
        {"shareLinksEnabled": 1},
        {"shareLinksEnabled": None},
        {"maxShareLinkHours": "168"},
        {"maxShareLinkHours": True},
        {"maxShareLinkHours": 0},
        {"maxShareLinkHours": 1.5},
        {"maxGenerationsPerRun": None},
        {"maxGenerationsPerRun": -1},
        {"maxVisionItemsPerStep": False},
        {"maxVisionItemsPerStep": [100]},
    ],
)
def test_a_present_key_of_the_wrong_type_or_below_one_raises(pipelines):
    with pytest.raises(NodeContractError):
        read_pipeline_guards(_http(200, _settings(**pipelines)), "t-1")


def test_no_pipelines_section_raises_as_phase_2_does():
    with pytest.raises(NodeContractError):
        read_pipeline_guards(_http(200, {"data": {"tenantId": "t-1"}}), "t-1")


def test_a_refusal_fails_with_its_status_and_code():
    body = {"error": {"code": "FORBIDDEN", "message": "no"}}
    with pytest.raises(ServiceDeniedError) as excinfo:
        read_pipeline_guards(_http(403, body), "t-1")
    assert excinfo.value.code == "FORBIDDEN"


def test_a_server_failure_fails_the_step_not_a_default():
    with pytest.raises(ServiceFailedError):
        read_pipeline_guards(_http(500, {}), "t-1")
