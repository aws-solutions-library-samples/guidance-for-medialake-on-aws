"""The operator-triggered domain self-test.

The single most important property: there is no path through this function that
reports ``healthy`` without having read ``healthy`` from the domain itself. Every
other outcome — absent endpoint, timeout, garbage response — must be ``unknown`` or
worse, because the whole reason the self-test exists is to catch a broken deploy
that CloudWatch reports as merely quiet.
"""

from __future__ import annotations

import json
import urllib.error
from unittest.mock import MagicMock, patch

import pytest
from services import selftest

from tests._support.signing import RecordingSigner


class _FakeResponse:
    def __init__(self, payload: dict):
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


@pytest.fixture(autouse=True)
def _api_base(monkeypatch):
    monkeypatch.setenv("API_BASE_URL", "https://api.example.test/v1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")


@pytest.fixture(autouse=True)
def _signing():
    """Stub signing so the tests exercise outcome mapping, not botocore."""
    session = MagicMock()
    session.return_value.get_credentials.return_value.get_frozen_credentials.return_value = (
        MagicMock()
    )
    with (
        patch("botocore.session.Session", session),
        patch("shared_utilities.service_signing.sign_platform_request", RecordingSigner()),
    ):
        yield


def _run(response=None, error: Exception | None = None) -> dict:
    opener = MagicMock(side_effect=error) if error else MagicMock(return_value=response)
    with patch("urllib.request.urlopen", opener):
        return selftest.run_domain_selftest("reviews")


class TestAHealthyDomain:
    def test_a_healthy_band_is_reported_as_healthy(self):
        outcome = _run(
            _FakeResponse(
                {
                    "data": {
                        "domain": "reviews",
                        "band": "healthy",
                        "coldStart": False,
                        "buildVersion": "abc123",
                        "checks": [{"id": "reviews-table", "band": "healthy", "latencyMs": 11}],
                    }
                }
            )
        )
        assert outcome["band"] == "healthy"
        assert outcome["buildVersion"] == "abc123"
        assert outcome["checks"][0]["id"] == "reviews-table"
        assert outcome["reason"] == ""

    def test_per_check_detail_is_passed_through(self):
        """A 3-second timeout and an 8-millisecond refusal are different problems, so
        the latencies have to survive the round trip."""
        outcome = _run(
            _FakeResponse(
                {
                    "data": {
                        "band": "degraded",
                        "checks": [
                            {"id": "a", "band": "healthy", "latencyMs": 8},
                            {"id": "b", "band": "error", "latencyMs": 3021, "error": "Timeout"},
                        ],
                    }
                }
            )
        )
        assert outcome["band"] == "degraded"
        assert [c["latencyMs"] for c in outcome["checks"]] == [8, 3021]

    def test_latency_is_always_measured(self):
        outcome = _run(_FakeResponse({"data": {"band": "healthy"}}))
        assert outcome["latencyMs"] >= 0


class TestNeverGreenWithoutEvidence:
    def test_a_missing_endpoint_is_unknown_not_healthy(self):
        """Most domains have no health route until each rolls one out. Reporting
        that as green would be inventing evidence for the exact case this exists to
        catch."""
        outcome = _run(
            error=urllib.error.HTTPError("u", 404, "Not Found", {}, None)  # type: ignore[arg-type]
        )
        assert outcome["band"] == "unknown"
        assert "does not expose a health endpoint" in outcome["reason"]

    def test_a_403_is_treated_the_same_as_a_404(self):
        """An unmapped route fails closed at the edge authorizer with 403 rather than
        404, so operationally the two mean the same thing here."""
        outcome = _run(
            error=urllib.error.HTTPError("u", 403, "Forbidden", {}, None)  # type: ignore[arg-type]
        )
        assert outcome["band"] == "unknown"

    def test_a_server_error_is_an_error(self):
        outcome = _run(
            error=urllib.error.HTTPError("u", 500, "Boom", {}, None)  # type: ignore[arg-type]
        )
        assert outcome["band"] == "error"
        assert "HTTP 500" in outcome["reason"]

    def test_an_unreachable_domain_is_an_error(self):
        outcome = _run(error=urllib.error.URLError("connection refused"))
        assert outcome["band"] == "error"
        assert "unreachable" in outcome["reason"]

    def test_a_timeout_is_an_error(self):
        outcome = _run(error=TimeoutError("timed out"))
        assert outcome["band"] == "error"

    def test_malformed_json_is_unknown(self):
        broken = MagicMock()
        broken.read.return_value = b"not json"
        broken.__enter__ = lambda self: self
        broken.__exit__ = lambda *_a: False
        outcome = _run(broken)
        assert outcome["band"] == "unknown"
        assert "malformed" in outcome["reason"]

    def test_a_response_with_no_band_is_unknown(self):
        outcome = _run(_FakeResponse({"data": {"domain": "reviews"}}))
        assert outcome["band"] == "unknown"
        assert "no health band" in outcome["reason"]

    def test_an_invented_vocabulary_cannot_report_itself_green(self):
        """`resolve_band` defaults unrecognised values to unknown, never healthy."""
        outcome = _run(_FakeResponse({"data": {"band": "totally-fine"}}))
        assert outcome["band"] == "unknown"

    def test_a_legacy_alias_is_normalised_rather_than_rejected(self):
        """Aliases are accepted on input only — this is how a not-yet-converted domain
        still renders correctly."""
        outcome = _run(_FakeResponse({"data": {"band": "green"}}))
        assert outcome["band"] == "healthy"

    def test_an_unconfigured_base_url_is_unknown(self, monkeypatch):
        monkeypatch.delenv("API_BASE_URL", raising=False)
        assert selftest.run_domain_selftest("reviews")["band"] == "unknown"


class TestTheRequest:
    def test_it_calls_the_domains_own_health_path(self):
        opener = MagicMock(return_value=_FakeResponse({"data": {"band": "healthy"}}))
        with patch("urllib.request.urlopen", opener):
            selftest.run_domain_selftest("reviews")

        request = opener.call_args[0][0]
        assert request.full_url == "https://api.example.test/v1/reviews/health"
        assert request.get_method() == "GET"

    def test_the_call_is_bounded_by_a_timeout(self):
        """A slow-but-working domain still has to return inside this API's budget."""
        opener = MagicMock(return_value=_FakeResponse({"data": {"band": "healthy"}}))
        with patch("urllib.request.urlopen", opener):
            selftest.run_domain_selftest("reviews")

        assert opener.call_args.kwargs["timeout"] == selftest.SELFTEST_TIMEOUT_SECONDS

    def test_the_tenant_is_forwarded_when_supplied(self):
        opener = MagicMock(return_value=_FakeResponse({"data": {"band": "healthy"}}))
        with patch("urllib.request.urlopen", opener):
            selftest.run_domain_selftest("reviews", tenant_id="t-1")

        headers = {k.lower(): v for k, v in opener.call_args[0][0].headers.items()}
        assert headers.get("x-tenant-id") == "t-1"

    def test_the_domain_is_always_echoed_back(self):
        assert _run(_FakeResponse({"data": {"band": "healthy"}}))["domain"] == "reviews"
