"""Unit tests for the Integration Service gateway.

Deploy-time integration_reference → secretArn resolution must fail closed:
unresolvable (404), inactive (400 / non-active status), and unreachable
service all raise IntegrationResolutionError with a stable code.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
import requests
from infra.integrations_gateway import (
    IntegrationResolutionError,
    IntegrationsGateway,
)

ENDPOINT = "https://api.example.com/v1"


def _response(status_code: int, body: dict | str) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = body if isinstance(body, str) else json.dumps(body)
    return resp


def _gateway() -> IntegrationsGateway:
    return IntegrationsGateway(endpoint=ENDPOINT)


class TestResolveSecretArn:
    def test_resolves_active_integration(self):
        body = {
            "data": {
                "integrationId": "int_1",
                "secretArn": "arn:aws:secretsmanager:us-east-1:123:secret:x",
                "status": "active",
            }
        }
        with patch(
            "infra.integrations_gateway._signed_post",
            return_value=_response(200, body),
        ) as mock_post:
            arn = _gateway().resolve_secret_arn("t_1", "int_1")
        assert arn == "arn:aws:secretsmanager:us-east-1:123:secret:x"
        # Calls the standard, capability-gated resolve route (not /internal/*).
        assert mock_post.call_args.args[0] == f"{ENDPOINT}/integrations/int_1/resolve"
        headers = mock_post.call_args.kwargs["headers"]
        # Tenant header is forwarded; X-Source-Service lets the authorizer resolve
        # SERVICE#pipelines-api and satisfy integrations.credentials:resolve.
        assert headers["X-Tenant-ID"] == "t_1"
        assert headers["X-Source-Service"] == "pipelines-api"
        # No credential material or consumer is sent in the request body.
        assert mock_post.call_args.args[1] == {}

    def test_snake_case_secret_arn_accepted(self):
        body = {"data": {"secret_arn": "arn:aws:secretsmanager:::s", "status": "active"}}
        with patch(
            "infra.integrations_gateway._signed_post",
            return_value=_response(200, body),
        ):
            assert _gateway().resolve_secret_arn("t", "i") == "arn:aws:secretsmanager:::s"

    def test_a_rotating_integration_resolves(self):
        # The ARN is stable across a rotation; a deploy that lands mid-rotation must
        # not fail for it.
        body = {"data": {"secretArn": "arn:aws:secretsmanager:::s", "status": "rotating"}}
        with patch(
            "infra.integrations_gateway._signed_post",
            return_value=_response(200, body),
        ):
            assert _gateway().resolve_secret_arn("t", "i") == "arn:aws:secretsmanager:::s"

    @pytest.mark.parametrize("status", ["revoked", "expired", "deleted", "inactive"])
    def test_other_statuses_still_fail_closed(self, status):
        body = {"data": {"secretArn": "arn:aws:secretsmanager:::s", "status": status}}
        with (
            patch(
                "infra.integrations_gateway._signed_post",
                return_value=_response(200, body),
            ),
            pytest.raises(IntegrationResolutionError) as e,
        ):
            _gateway().resolve_secret_arn("t", "i")
        assert e.value.code == "INTEGRATION_NOT_ACTIVE"


class TestFailClosed:
    def test_empty_reference_raises(self):
        with pytest.raises(IntegrationResolutionError) as e:
            _gateway().resolve_secret_arn("t", "")
        assert e.value.code == "INTEGRATION_NOT_FOUND"

    def test_missing_endpoint_raises(self, monkeypatch):
        monkeypatch.delenv("PLATFORM_API_BASE_URL", raising=False)
        gw = IntegrationsGateway(endpoint="")
        with pytest.raises(IntegrationResolutionError) as e:
            gw.resolve_secret_arn("t", "int_1")
        assert e.value.code == "INTEGRATION_SERVICE_UNAVAILABLE"

    def test_404_not_found(self):
        with patch(
            "infra.integrations_gateway._signed_post",
            return_value=_response(404, {}),
        ):
            with pytest.raises(IntegrationResolutionError) as e:
                _gateway().resolve_secret_arn("t", "ghost")
        assert e.value.code == "INTEGRATION_NOT_FOUND"

    def test_400_not_active(self):
        with patch(
            "infra.integrations_gateway._signed_post",
            return_value=_response(400, {}),
        ):
            with pytest.raises(IntegrationResolutionError) as e:
                _gateway().resolve_secret_arn("t", "int_1")
        assert e.value.code == "INTEGRATION_NOT_ACTIVE"

    def test_inactive_status_in_payload(self):
        body = {"data": {"secretArn": "arn:x", "status": "expired"}}
        with patch(
            "infra.integrations_gateway._signed_post",
            return_value=_response(200, body),
        ):
            with pytest.raises(IntegrationResolutionError) as e:
                _gateway().resolve_secret_arn("t", "int_1")
        assert e.value.code == "INTEGRATION_NOT_ACTIVE"

    @pytest.mark.parametrize("status", [401, 403])
    def test_authorization_rejection_is_distinct_and_not_an_outage(self, status):
        """A missing capability must not masquerade as a transient outage.

        The resolve route is capability-gated, so 401/403 means this service's
        identity is unseeded or lacks ``integrations.credentials:resolve`` — a
        permanent misconfiguration. Reporting INTEGRATION_SERVICE_UNAVAILABLE would
        send an operator hunting a non-existent outage, and implies a retry will help.
        """
        with patch(
            "infra.integrations_gateway._signed_post",
            return_value=_response(status, {"error": {"code": "FORBIDDEN"}}),
        ):
            with pytest.raises(IntegrationResolutionError) as e:
                _gateway().resolve_secret_arn("t", "int_1")
        assert e.value.code == "INTEGRATION_RESOLUTION_FORBIDDEN"
        assert "not retryable" in str(e.value)

    def test_network_error_unavailable(self):
        with patch(
            "infra.integrations_gateway._signed_post",
            side_effect=requests.ConnectionError("down"),
        ):
            with pytest.raises(IntegrationResolutionError) as e:
                _gateway().resolve_secret_arn("t", "int_1")
        assert e.value.code == "INTEGRATION_SERVICE_UNAVAILABLE"

    def test_5xx_unavailable(self):
        with patch(
            "infra.integrations_gateway._signed_post",
            return_value=_response(503, "oops"),
        ):
            with pytest.raises(IntegrationResolutionError) as e:
                _gateway().resolve_secret_arn("t", "int_1")
        assert e.value.code == "INTEGRATION_SERVICE_UNAVAILABLE"

    def test_missing_secret_arn_unavailable(self):
        with patch(
            "infra.integrations_gateway._signed_post",
            return_value=_response(200, {"data": {"status": "active"}}),
        ):
            with pytest.raises(IntegrationResolutionError) as e:
                _gateway().resolve_secret_arn("t", "int_1")
        assert e.value.code == "INTEGRATION_SERVICE_UNAVAILABLE"

    def test_malformed_json_unavailable(self):
        with patch(
            "infra.integrations_gateway._signed_post",
            return_value=_response(200, "<html>"),
        ):
            with pytest.raises(IntegrationResolutionError) as e:
                _gateway().resolve_secret_arn("t", "int_1")
        assert e.value.code == "INTEGRATION_SERVICE_UNAVAILABLE"


class TestEnsureSfnTarget:
    """Implicit registration of an external state machine target.

    The contract here is the deliberate opposite of ``resolve_secret_arn``'s: this
    method must NEVER raise. An unresolved integration reference means the deploy
    would wire a node to a credential that does not exist, so failing closed is
    right. An un-materialised SFN target means the deploy is complete and correct
    and only one node will fail at run time — with a message that already names the
    registry. Aborting the whole deploy would trade a diagnosable per-node failure
    for an undiagnosable pipeline-wide one.
    """

    def test_created_reports_ok(self):
        with patch(
            "infra.integrations_gateway._signed_post",
            return_value=_response(201, {"data": {"targetId": "speech-diarization"}}),
        ) as mock_post:
            ok, detail = _gateway().ensure_sfn_target("t_1", "speech-diarization")
        assert ok is True
        assert detail == "registered"
        headers = mock_post.call_args.kwargs["headers"]
        assert headers["X-Tenant-ID"] == "t_1"
        # Without this header the shared authorizer cannot resolve the caller to
        # SERVICE#pipelines-api and the capability check denies the route.
        assert headers["X-Source-Service"] == "pipelines-api"

    def test_already_registered_reports_ok_too(self):
        """A redeploy is the common case and must not look like a failure."""
        with patch(
            "infra.integrations_gateway._signed_post",
            return_value=_response(200, {"data": {"created": False}}),
        ):
            ok, detail = _gateway().ensure_sfn_target("t", "speech-diarization")
        assert ok is True
        assert detail == "already registered"

    def test_posts_the_target_id_and_never_an_arn(self):
        """Free-form ARN entry stays prohibited — the wire carries a slug only.

        The key is ``target_id``, snake_case. ``parse_request_body`` does no case
        conversion on the way in, so a camelCase ``targetId`` binds to nothing and the
        route answers 400 for a missing field — a failure that would only ever show up
        on a real deploy.
        """
        with patch(
            "infra.integrations_gateway._signed_post",
            return_value=_response(201, {"data": {}}),
        ) as mock_post:
            _gateway().ensure_sfn_target("t", "speech-diarization")
        body = mock_post.call_args.args[1]
        assert body == {"target_id": "speech-diarization"}
        assert not any("arn:" in str(v) for v in body.values())

    def test_calls_the_ensure_route(self):
        with patch(
            "infra.integrations_gateway._signed_post",
            return_value=_response(201, {"data": {}}),
        ) as mock_post:
            _gateway().ensure_sfn_target("t", "speech-diarization")
        assert mock_post.call_args.args[0] == f"{ENDPOINT}/integrations/sfn-targets/ensure"

    @pytest.mark.parametrize("status", [400, 403, 404, 409, 500, 502])
    def test_an_error_status_is_reported_not_raised(self, status):
        with patch(
            "infra.integrations_gateway._signed_post",
            return_value=_response(status, {"error": {"code": "NOPE"}}),
        ):
            ok, detail = _gateway().ensure_sfn_target("t", "speech-diarization")
        assert ok is False
        assert str(status) in detail

    def test_an_unreachable_service_is_reported_not_raised(self):
        with patch(
            "infra.integrations_gateway._signed_post",
            side_effect=requests.ConnectionError("boom"),
        ):
            ok, detail = _gateway().ensure_sfn_target("t", "speech-diarization")
        assert ok is False
        assert "unreachable" in detail

    def test_an_empty_target_id_short_circuits(self):
        with patch("infra.integrations_gateway._signed_post") as mock_post:
            ok, detail = _gateway().ensure_sfn_target("t", "")
        assert ok is False
        assert detail == "empty target id"
        mock_post.assert_not_called()

    def test_a_missing_endpoint_short_circuits(self):
        with patch("infra.integrations_gateway._signed_post") as mock_post:
            ok, detail = IntegrationsGateway(endpoint="").ensure_sfn_target("t", "x")
        assert ok is False
        assert "PLATFORM_API_BASE_URL" in detail
        mock_post.assert_not_called()
