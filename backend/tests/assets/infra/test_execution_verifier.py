"""Tests — the execution-mode verification gateway.

The verifier is an HTTP client of the Pipelines Service's internal
verification route (IAM SigV4). Contract under test: fail-closed on every
failure mode (endpoint unset, non-200, malformed body, network error,
unresolved run), correct parsing of the verified shape, and per-container
caching of VERIFIED results only (a miss may be pointer-ingest lag and must
stay retryable).
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from infra.execution_verifier import ExecutionVerification, PipelineExecutionVerifier

TENANT = "tenant-a"
RUN = "nr-42"
# The base URL carries the ``/v1`` stage; route paths below are bare.
ENDPOINT = "https://api.example.com/v1"

_VERIFIER_MODULE = "infra.execution_verifier"


def _response(status_code: int = 200, data: dict | None = None, text: str | None = None):
    response = MagicMock()
    response.status_code = status_code
    response.text = text if text is not None else json.dumps({"data": data or {}})
    return response


def _verified_payload(**overrides) -> dict:
    payload = {"verified": True, "isTest": False, "isDraft": False, "executionId": "exec-1"}
    payload.update(overrides)
    return payload


class TestFailClosed:
    def test_no_endpoint_is_unverified(self):
        verifier = PipelineExecutionVerifier(endpoint="")
        assert verifier.verify(TENANT, RUN) == ExecutionVerification(verified=False)

    def test_empty_run_id_is_unverified(self):
        verifier = PipelineExecutionVerifier(endpoint=ENDPOINT)
        assert verifier.verify(TENANT, "") == ExecutionVerification(verified=False)

    @patch(f"{_VERIFIER_MODULE}.signed_request")
    def test_non_200_is_unverified(self, mock_request):
        mock_request.return_value = _response(status_code=503, text="oops")
        verifier = PipelineExecutionVerifier(endpoint=ENDPOINT)
        assert verifier.verify(TENANT, RUN).verified is False

    @patch(f"{_VERIFIER_MODULE}.signed_request")
    def test_network_error_is_unverified(self, mock_request):
        mock_request.side_effect = ConnectionError("boom")
        verifier = PipelineExecutionVerifier(endpoint=ENDPOINT)
        assert verifier.verify(TENANT, RUN).verified is False

    @patch(f"{_VERIFIER_MODULE}.signed_request")
    def test_malformed_body_is_unverified(self, mock_request):
        mock_request.return_value = _response(text="not-json")
        verifier = PipelineExecutionVerifier(endpoint=ENDPOINT)
        assert verifier.verify(TENANT, RUN).verified is False

    @patch(f"{_VERIFIER_MODULE}.signed_request")
    def test_unresolved_run_is_unverified(self, mock_request):
        mock_request.return_value = _response(data={"verified": False, "executionId": None})
        verifier = PipelineExecutionVerifier(endpoint=ENDPOINT)
        assert verifier.verify(TENANT, RUN).verified is False


class TestVerified:
    @patch(f"{_VERIFIER_MODULE}.signed_request")
    def test_production_run(self, mock_request):
        mock_request.return_value = _response(data=_verified_payload())
        verifier = PipelineExecutionVerifier(endpoint=ENDPOINT)

        verification = verifier.verify(TENANT, RUN)

        assert verification == ExecutionVerification(
            verified=True, is_test=False, is_draft=False, execution_id="exec-1"
        )
        assert verification.production_eligible is True

    @patch(f"{_VERIFIER_MODULE}.signed_request")
    def test_test_run_is_not_production_eligible(self, mock_request):
        mock_request.return_value = _response(data=_verified_payload(isTest=True))
        verifier = PipelineExecutionVerifier(endpoint=ENDPOINT)

        verification = verifier.verify(TENANT, RUN)

        assert verification.verified is True
        assert verification.is_test is True
        assert verification.production_eligible is False

    @patch(f"{_VERIFIER_MODULE}.signed_request")
    def test_draft_run_is_not_production_eligible(self, mock_request):
        mock_request.return_value = _response(data=_verified_payload(isDraft=True))
        verifier = PipelineExecutionVerifier(endpoint=ENDPOINT)

        assert verifier.verify(TENANT, RUN).production_eligible is False

    @patch(f"{_VERIFIER_MODULE}.signed_request")
    def test_sends_tenant_and_source_service_headers(self, mock_request):
        mock_request.return_value = _response(data=_verified_payload())
        verifier = PipelineExecutionVerifier(endpoint=ENDPOINT)

        verifier.verify(TENANT, RUN)

        _, kwargs = mock_request.call_args
        assert kwargs["headers"]["X-Tenant-ID"] == TENANT
        assert "X-Source-Service" in kwargs["headers"]
        url = mock_request.call_args[0][1]
        assert url == f"{ENDPOINT}/pipelines/node-runs/{RUN}/verification"


class TestCaching:
    @patch(f"{_VERIFIER_MODULE}.signed_request")
    def test_verified_result_is_cached_per_run(self, mock_request):
        mock_request.return_value = _response(data=_verified_payload())
        verifier = PipelineExecutionVerifier(endpoint=ENDPOINT)

        first = verifier.verify(TENANT, RUN)
        second = verifier.verify(TENANT, RUN)

        assert first == second
        assert mock_request.call_count == 1

    @patch(f"{_VERIFIER_MODULE}.signed_request")
    def test_unverified_result_is_not_cached(self, mock_request):
        # First call: unresolved (e.g. pointer-ingest lag) — must stay retryable.
        mock_request.side_effect = [
            _response(data={"verified": False}),
            _response(data=_verified_payload()),
        ]
        verifier = PipelineExecutionVerifier(endpoint=ENDPOINT)

        assert verifier.verify(TENANT, RUN).verified is False
        assert verifier.verify(TENANT, RUN).verified is True
        assert mock_request.call_count == 2

    @patch(f"{_VERIFIER_MODULE}.signed_request")
    def test_cache_is_tenant_scoped(self, mock_request):
        mock_request.return_value = _response(data=_verified_payload())
        verifier = PipelineExecutionVerifier(endpoint=ENDPOINT)

        verifier.verify(TENANT, RUN)
        verifier.verify("tenant-b", RUN)

        assert mock_request.call_count == 2


class TestTransientRetry:
    """A loaded platform returns 5xx/429 for a run that exists; retry, don't hold."""

    def _verifier(self):
        clock = {"t": 0.0}

        def sleep(seconds: float) -> None:
            clock["t"] += seconds

        return PipelineExecutionVerifier(endpoint=ENDPOINT, sleep=sleep, clock=lambda: clock["t"])

    @patch(f"{_VERIFIER_MODULE}.signed_request")
    def test_a_500_then_200_verifies(self, mock_request):
        mock_request.side_effect = [
            _response(status_code=500, text="Internal server error"),
            _response(data=_verified_payload()),
        ]
        result = self._verifier().verify(TENANT, RUN)
        assert result.verified is True
        assert mock_request.call_count == 2

    @patch(f"{_VERIFIER_MODULE}.signed_request")
    def test_a_throttle_and_a_network_error_are_retried(self, mock_request):
        mock_request.side_effect = [
            _response(status_code=429, text="Rate exceeded"),
            ConnectionError("reset"),
            _response(data=_verified_payload()),
        ]
        assert self._verifier().verify(TENANT, RUN).verified is True
        assert mock_request.call_count == 3

    @patch(f"{_VERIFIER_MODULE}.signed_request")
    def test_a_4xx_answer_is_not_retried(self, mock_request):
        mock_request.return_value = _response(status_code=404, text="no such run")
        assert self._verifier().verify(TENANT, RUN) == ExecutionVerification(verified=False)
        assert mock_request.call_count == 1

    @patch(f"{_VERIFIER_MODULE}.signed_request")
    def test_persistent_5xx_still_fails_closed_after_bounded_attempts(self, mock_request):
        mock_request.return_value = _response(status_code=503, text="oops")
        assert self._verifier().verify(TENANT, RUN) == ExecutionVerification(verified=False)
        assert 1 < mock_request.call_count <= 4
