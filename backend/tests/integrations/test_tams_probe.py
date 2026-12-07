"""The TAMS connection probe, against scripted HTTP clients (no network)."""

from __future__ import annotations

import base64
import json
import sys
from collections import deque
from pathlib import Path
from typing import Any

import pytest

_INTEGRATIONS_SRC = Path(__file__).resolve().parents[2] / "src" / "integrations"
_FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "layers"
    / "shared-utilities"
    / "tests"
    / "fixtures"
    / "tams-http-client.json"
)

# The probe imports ``domain`` and ``infra`` flat, as the Lambda layer lays them out.
for _name in list(sys.modules):
    if _name.split(".")[0] in ("domain", "infra"):
        _file = getattr(sys.modules[_name], "__file__", "") or ""
        if not _file.startswith(str(_INTEGRATIONS_SRC)):
            del sys.modules[_name]
if str(_INTEGRATIONS_SRC) in sys.path:
    sys.path.remove(str(_INTEGRATIONS_SRC))
sys.path.insert(0, str(_INTEGRATIONS_SRC))

from domain.probes import (  # noqa: E402
    CheckName,
    DefaultProbe,
    ProbeExpectations,
    ProbeKey,
    ProbeReason,
)
from domain.validation import InvalidTokenUrlError  # noqa: E402
from infra.probes import build_registry  # noqa: E402
from infra.probes.tams import TamsProbe  # noqa: E402

from shared_utilities.http_client import HttpResponse  # noqa: E402
from shared_utilities.http_exceptions import (  # noqa: E402
    HttpBadRequestError,
    HttpNetworkError,
    HttpNotFoundError,
    HttpServerError,
    HttpTimeoutError,
    HttpUnauthorizedError,
    HttpUnexpectedError,
)

SECRET = "client-secret-never-shown"
WRITE = ["tams-api/read", "tams-api/write", "tams-api/delete"]


def _service_sample() -> dict[str, Any]:
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))["service"]


def _jwt(scope: str) -> str:
    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{part({'alg': 'RS256'})}.{part({'scope': scope})}.sig"


def _ok(payload: Any) -> HttpResponse:
    return HttpResponse(
        status_code=200, headers={}, body=json.dumps(payload), elapsed_ms=1, attempts=1
    )


def _token(scope: str = " ".join(WRITE)) -> HttpResponse:
    return _ok({"access_token": _jwt(scope), "token_type": "Bearer", "expires_in": 3600})


def _error(cls: type, status: int | None, body: str | None = None):
    return cls(
        "upstream",
        upstream_status_code=status,
        response_body=body,
        endpoint="https://x",
        service_name="t",
    )


class Scripted:
    def __init__(self, *responses: Any) -> None:
        self.responses = deque(responses)
        self.requests: list[dict[str, Any]] = []

    def request(self, method: str, path: str, **kwargs: Any) -> HttpResponse:
        self.requests.append({"method": method, "path": path, **kwargs})
        result = self.responses.popleft()
        if isinstance(result, Exception):
            raise result
        return result

    def post(self, path: str, **kwargs: Any) -> HttpResponse:
        return self.request("POST", path, **kwargs)


class Harness:
    def __init__(self, token: Any = None, service: Any = None, *, now: float = 0.0) -> None:
        self.token = Scripted(*([token] if token is not None else []))
        self.api = Scripted(*([service] if service is not None else []))
        self.factory_calls: list[tuple[str, str]] = []
        self.checked_urls: list[str] = []
        self.blocked: dict[str, str] = {}
        self.now = now

    def factory(self, service_name: str, base_url: str):
        self.factory_calls.append((service_name, base_url))
        return self.token if service_name == "tams-probe-token" else self.api

    def url_check(self, url: str):
        self.checked_urls.append(url)
        if url in self.blocked:
            raise InvalidTokenUrlError(self.blocked[url])
        return ["203.0.113.1"]

    def probe(self) -> TamsProbe:
        return TamsProbe(
            http_factory=self.factory, url_check=self.url_check, clock=lambda: self.now
        )

    @property
    def request_count(self) -> int:
        return len(self.token.requests) + len(self.api.requests)


def _credentials(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "endpoint": "https://store.example.test/Prod",
        "tokenUrl": "https://auth.example.test/oauth2/token",
        "clientId": "client-id",
        "clientSecret": SECRET,
        "scopes": WRITE,
    }
    values.update(overrides)
    return {k: v for k, v in values.items() if v is not None}


def _run(harness: Harness, credentials=None, expect=ProbeExpectations.NONE, deadline=5.0):
    return harness.probe().run(credentials or _credentials(), expect, deadline)


def _status(outcome) -> dict[str, str]:
    return {check.name.value: check.status.value for check in outcome.checks}


# -------------------------------------------------------------------- passing


def test_write_credential_passes_with_facts_and_no_secret():
    harness = Harness(_token(), _ok(_service_sample()))

    outcome = _run(harness, expect=ProbeExpectations(purpose="write"))

    assert outcome.passed and outcome.reason == ProbeReason.OK
    facts = outcome.facts.model_dump(exclude_none=True)
    assert facts == {
        "endpoint_host": "store.example.test",
        "token_host": "auth.example.test",
        "granted_scopes": sorted(WRITE),
        "service_api_version": "7.0",
    }
    assert set(_status(outcome).values()) == {"passed"}
    serialized = json.dumps(
        {"facts": facts, "message": outcome.message, "checks": _status(outcome)}
    )
    assert SECRET not in serialized
    assert "access_token" not in serialized
    # The token was requested for the configured scopes, and sent only to the store.
    assert (
        "scope=tams-api%2Fread+tams-api%2Fwrite+tams-api%2Fdelete"
        in (harness.token.requests[0]["data"])
    )
    assert harness.api.requests[0]["path"] == "/service"
    assert harness.api.requests[0]["headers"]["Authorization"].startswith("Bearer ")
    assert harness.factory_calls == [
        ("tams-probe-token", "https://auth.example.test/oauth2/token"),
        ("tams-probe-api", "https://store.example.test/Prod"),
    ]


def test_the_serialized_outcome_never_holds_the_token():
    token = _jwt(" ".join(WRITE))
    harness = Harness(
        _ok({"access_token": token, "token_type": "Bearer", "expires_in": 60}),
        _ok(_service_sample()),
    )
    outcome = _run(harness)
    dumped = json.dumps(
        {
            "facts": outcome.facts.model_dump(mode="json"),
            "checks": [c.model_dump(mode="json") for c in outcome.checks],
            "message": outcome.message,
        }
    )
    assert token not in dumped and SECRET not in dumped


def test_read_only_passes_plain_and_fails_write_without_a_request():
    plain = Harness(_token("tams-api/read"), _ok(_service_sample()))
    assert _run(plain, _credentials(scopes="tams-api/read")).passed

    write = Harness()
    outcome = _run(write, _credentials(scopes="tams-api/read"), ProbeExpectations(purpose="write"))
    assert outcome.reason == ProbeReason.SCOPE_MISSING
    assert _status(outcome)["configured_scopes"] == "failed"
    assert "tams-api/delete" in outcome.message
    assert write.request_count == 0


def test_admin_in_the_secret_fails_write_before_any_request():
    harness = Harness()
    outcome = _run(
        harness,
        _credentials(scopes=[*WRITE, "tams-api/admin"]),
        ProbeExpectations(purpose="write"),
    )
    assert outcome.reason == ProbeReason.ADMIN_GRANTED
    assert harness.request_count == 0


def test_granted_scopes_narrower_than_configured_fail():
    harness = Harness(_token("tams-api/read tams-api/write"))
    outcome = _run(harness, expect=ProbeExpectations(purpose="write"))
    assert outcome.reason == ProbeReason.SCOPE_MISSING
    assert _status(outcome)["granted_scopes"] == "failed"
    assert _status(outcome)["service_reachable"] == "skipped"
    assert outcome.facts.granted_scopes == ["tams-api/read", "tams-api/write"]


def test_webhook_purpose_passes_read_and_write_without_delete():
    scopes = "tams-api/read tams-api/write"
    harness = Harness(_token(scopes), _ok(_service_sample()))
    outcome = _run(harness, _credentials(scopes=scopes), ProbeExpectations(purpose="webhook"))
    assert outcome.passed and outcome.reason == ProbeReason.OK
    assert set(_status(outcome).values()) == {"passed"}


def test_webhook_purpose_refuses_admin_before_any_request():
    harness = Harness()
    outcome = _run(
        harness,
        _credentials(scopes="tams-api/read tams-api/write tams-api/admin"),
        ProbeExpectations(purpose="webhook"),
    )
    assert outcome.reason == ProbeReason.ADMIN_GRANTED
    assert harness.request_count == 0


def test_webhook_purpose_refuses_a_missing_write_before_any_request():
    harness = Harness()
    outcome = _run(
        harness, _credentials(scopes="tams-api/read"), ProbeExpectations(purpose="webhook")
    )
    assert outcome.reason == ProbeReason.SCOPE_MISSING
    assert "tams-api/write" in outcome.message
    assert "tams-api/delete" not in outcome.message
    assert harness.request_count == 0


def test_webhook_purpose_refuses_a_grant_narrower_than_write():
    harness = Harness(_token("tams-api/read"))
    outcome = _run(
        harness,
        _credentials(scopes="tams-api/read tams-api/write"),
        ProbeExpectations(purpose="webhook"),
    )
    assert outcome.reason == ProbeReason.SCOPE_MISSING
    assert _status(outcome)["granted_scopes"] == "failed"


def test_read_purpose_does_not_refuse_admin():
    # Unchanged: admin is refused only for the write integrations (write, webhook).
    scopes = "tams-api/read tams-api/admin"
    harness = Harness(_token(scopes), _ok(_service_sample()))
    assert _run(harness, _credentials(scopes=scopes), ProbeExpectations(purpose="read")).passed


def test_required_scopes_are_added_to_the_purpose():
    harness = Harness()
    outcome = _run(
        harness, expect=ProbeExpectations(purpose="read", required_scopes=frozenset({"x/y"}))
    )
    assert outcome.reason == ProbeReason.SCOPE_MISSING
    assert "x/y" in outcome.message


# ------------------------------------------------------------- error table


@pytest.mark.parametrize(
    ("token", "reason"),
    (
        (_error(HttpBadRequestError, 400, '{"error":"invalid_scope"}'), ProbeReason.SCOPE_MISSING),
        (_error(HttpBadRequestError, 400, '{"error":"invalid_client"}'), ProbeReason.AUTH_REFUSED),
        (
            _error(HttpBadRequestError, 400, '{"error":"unauthorized_client"}'),
            ProbeReason.AUTH_REFUSED,
        ),
        (_error(HttpBadRequestError, 400, '{"error":"invalid_grant"}'), ProbeReason.AUTH_REFUSED),
        (_error(HttpBadRequestError, 400, "not json"), ProbeReason.UPSTREAM_ERROR),
        (_error(HttpUnauthorizedError, 401), ProbeReason.AUTH_REFUSED),
        (_error(HttpUnauthorizedError, 403), ProbeReason.AUTH_REFUSED),
        (_error(HttpNetworkError, None), ProbeReason.UNREACHABLE),
        (_error(HttpTimeoutError, None), ProbeReason.UNREACHABLE),
        (_error(HttpServerError, 503), ProbeReason.UPSTREAM_ERROR),
        (_error(HttpUnexpectedError, 302), ProbeReason.UPSTREAM_ERROR),
        (_ok({"token_type": "Bearer"}), ProbeReason.UPSTREAM_ERROR),
        (
            HttpResponse(status_code=200, headers={}, body="<html>", elapsed_ms=1, attempts=1),
            ProbeReason.UPSTREAM_ERROR,
        ),
    ),
)
def test_token_endpoint_failures(token, reason):
    harness = Harness(token)
    outcome = _run(harness)
    assert outcome.reason == reason
    assert _status(outcome)["token_granted"] == "failed"
    assert _status(outcome)["service_reachable"] == "skipped"
    assert harness.api.requests == []
    assert SECRET not in outcome.message


@pytest.mark.parametrize(
    ("service", "reason"),
    (
        (_error(HttpUnauthorizedError, 403), ProbeReason.AUTH_REFUSED),
        (_error(HttpNotFoundError, 404), ProbeReason.NOT_A_TAMS_STORE),
        (_ok({"type": "not-tams"}), ProbeReason.NOT_A_TAMS_STORE),
        (_ok([1, 2]), ProbeReason.NOT_A_TAMS_STORE),
        (
            HttpResponse(status_code=200, headers={}, body="<html>", elapsed_ms=1, attempts=1),
            ProbeReason.NOT_A_TAMS_STORE,
        ),
        (_error(HttpNetworkError, None), ProbeReason.UNREACHABLE),
        (_error(HttpTimeoutError, None), ProbeReason.UNREACHABLE),
        (_error(HttpServerError, 500), ProbeReason.UPSTREAM_ERROR),
        (_error(HttpUnexpectedError, 302), ProbeReason.UPSTREAM_ERROR),
    ),
)
def test_service_failures(service, reason):
    outcome = _run(Harness(_token(), service))
    assert outcome.reason == reason
    assert _status(outcome)["service_reachable"] == "failed"
    assert outcome.facts.granted_scopes == sorted(WRITE)


def test_a_401_from_the_store_is_auth_refused_after_one_request():
    harness = Harness(_token(), _error(HttpUnauthorizedError, 401))
    outcome = _run(harness)
    assert outcome.reason == ProbeReason.AUTH_REFUSED
    assert len(harness.api.requests) == 1


def test_redirects_are_not_followed_by_the_default_clients():
    from infra.probes.tams import _http_client  # noqa: PLC0415

    client = _http_client("tams-probe-api", "https://store.example.test")
    assert client._config.follow_redirects is False
    assert client._config.retry_policy.max_attempts == 1
    assert client._config.propagate_context is False


def test_the_budget_waits_out_a_cold_store():
    # A store idle for a few minutes took over 2 s to answer its first GET /service on
    # a test deployment; each request gets 5 s, and the budget covers both with room for the DNS
    # checks while staying well under API Gateway's 29 s.
    from domain.probes import PROBE_BUDGET_SECONDS  # noqa: PLC0415
    from infra.probes.tams import (  # noqa: PLC0415
        MIN_STEP_SECONDS,
        REQUEST_TIMEOUT_SECONDS,
        _http_client,
    )

    assert REQUEST_TIMEOUT_SECONDS >= 5
    assert _http_client("tams-probe-api", "https://store.example.test")._config.timeout_seconds == (
        REQUEST_TIMEOUT_SECONDS
    )
    assert 2 * REQUEST_TIMEOUT_SECONDS + MIN_STEP_SECONDS < PROBE_BUDGET_SECONDS < 15


def test_a_slow_first_answer_inside_the_budget_passes():
    harness = Harness(_token(), _ok(_service_sample()))
    harness.now = 3.0  # the token step left the clock 3 s in, as a cold store would
    outcome = _run(harness, deadline=12.0)
    assert outcome.passed
    assert _status(outcome)["service_reachable"] == "passed"


@pytest.mark.parametrize("field", ("endpoint", "tokenUrl"))
def test_a_blocked_url_is_not_allowed(field):
    harness = Harness()
    credentials = _credentials()
    harness.blocked[credentials[field]] = "URL resolves to a non-public address"
    outcome = _run(harness, credentials)
    assert outcome.reason == ProbeReason.URL_NOT_ALLOWED
    assert field in outcome.message
    assert harness.request_count == 0


def test_an_unresolvable_host_is_unreachable():
    harness = Harness()
    credentials = _credentials()
    harness.blocked[credentials["tokenUrl"]] = "DNS resolution failed for hostname 'x'"
    assert _run(harness, credentials).reason == ProbeReason.UNREACHABLE


@pytest.mark.parametrize(
    ("field", "url"),
    (
        ("endpoint", "http://store.example.test/Prod"),
        ("tokenUrl", "http://auth.example.test/oauth2/token"),
    ),
)
def test_a_plain_http_url_is_not_allowed(field, url):
    harness = Harness()
    outcome = _run(harness, _credentials(**{field: url}))
    assert outcome.reason == ProbeReason.URL_NOT_ALLOWED
    assert outcome.message == f"{field} is not a public https URL"
    assert _status(outcome)["credential_complete"] == "passed"
    assert _status(outcome)["urls_allowed"] == "failed"
    assert harness.checked_urls == []
    assert harness.request_count == 0


def test_both_urls_are_ssrf_checked():
    harness = Harness(_token(), _ok(_service_sample()))
    _run(harness)
    assert harness.checked_urls == [
        "https://auth.example.test/oauth2/token",
        "https://store.example.test/Prod",
    ]


@pytest.mark.parametrize("field", ("endpoint", "tokenUrl", "clientId", "clientSecret", "scopes"))
def test_a_missing_field_is_credential_incomplete(field):
    credentials = _credentials()
    del credentials[field]
    outcome = _run(Harness(), credentials)
    assert outcome.reason == ProbeReason.CREDENTIAL_INCOMPLETE
    assert field in outcome.message
    assert _status(outcome) == {
        "credential_complete": "failed",
        "urls_allowed": "skipped",
        "configured_scopes": "skipped",
        "token_granted": "skipped",
        "granted_scopes": "skipped",
        "service_reachable": "skipped",
    }


def test_a_short_deadline_is_unreachable_without_a_request():
    harness = Harness(now=4.8)
    outcome = _run(harness, deadline=5.0)
    assert outcome.reason == ProbeReason.UNREACHABLE
    assert _status(outcome)["token_granted"] == "failed"
    assert harness.request_count == 0


def test_configured_scopes_is_skipped_without_an_expectation():
    outcome = _run(Harness(_token(), _ok(_service_sample())))
    assert _status(outcome)["configured_scopes"] == "skipped"
    assert _status(outcome)["granted_scopes"] == "passed"
    assert [c.name for c in outcome.checks][0] == CheckName.CREDENTIAL_COMPLETE


def test_endpoint_host():
    probe = TamsProbe()
    assert probe.endpoint_host({"endpoint": "https://Store.Example.test/Prod"}) == (
        "store.example.test"
    )
    assert probe.endpoint_host({}) is None
    assert probe.endpoint_host({"endpoint": "nonsense"}) is None
    assert probe.endpoint_host({"endpoint": 3}) is None


def test_the_built_registry_serves_tams_and_defaults_the_rest():
    registry = build_registry()
    assert isinstance(registry.for_key(ProbeKey("TAMS", "storage_connector")), TamsProbe)
    assert isinstance(registry.for_key(ProbeKey("tams", "custom")), DefaultProbe)
