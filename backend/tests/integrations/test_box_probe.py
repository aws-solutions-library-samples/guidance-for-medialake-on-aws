"""The Box connection probe, and re-keying a Box integration, against fakes (no network)."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

# ``domain`` and ``infra`` are imported flat, as the Lambda layer lays them out.
_INTEGRATIONS_SRC = Path(__file__).resolve().parents[2] / "src" / "integrations"
for _name in list(sys.modules):
    if _name.split(".")[0] in ("domain", "infra"):
        _file = getattr(sys.modules[_name], "__file__", "") or ""
        if not _file.startswith(str(_INTEGRATIONS_SRC)):
            del sys.modules[_name]
if str(_INTEGRATIONS_SRC) in sys.path:
    sys.path.remove(str(_INTEGRATIONS_SRC))
sys.path.insert(0, str(_INTEGRATIONS_SRC))

from domain.probes import ProbeExpectations, ProbeKey, ProbeReason  # noqa: E402
from domain.services import IntegrationService  # noqa: E402
from domain.validation import InvalidTokenUrlError  # noqa: E402
from infra.probes import build_registry  # noqa: E402
from infra.probes.box import BoxProbe  # noqa: E402

from shared_utilities.http_client import HttpResponse  # noqa: E402
from shared_utilities.http_exceptions import (  # noqa: E402
    HttpNetworkError,
    HttpServerError,
    HttpUnauthorizedError,
)

CREDENTIALS = {
    "clientId": "id",
    "clientSecret": "s",
    "accessToken": "stored-access-token",
    "scopes": "root_readwrite manage_webhook",
}


class Http:
    def __init__(self, outcome: Any):
        self.outcome = outcome
        self.requests: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, url: str):
        self.url = url
        return self

    def get(self, path: str, **kwargs: Any):
        self.requests.append((self.url, kwargs))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return HttpResponse(200, {}, json.dumps(self.outcome), 1.0, 1)


def _probe(outcome: Any = None, **kw: Any):
    http = Http({"id": "11446498", "login": "user@example.com"} if outcome is None else outcome)
    return BoxProbe(
        http_factory=http,
        url_check=kw.pop("url_check", lambda u: ["203.0.113.1"]),
        clock=lambda: 0.0,
    ), http


def _run(probe, credentials=CREDENTIALS, expect=ProbeExpectations.NONE):
    return probe.run(credentials, expect, 12.0)


def test_registered_for_box_storage_connectors_only():
    registry = build_registry()
    assert registry.for_key(ProbeKey("box", "storage_connector")).name == "box"
    assert registry.for_key(ProbeKey("box", "custom")).name == "default"


def test_passes_with_a_get_users_me_using_the_stored_token():
    probe, http = _probe()
    outcome = _run(probe)
    assert outcome.passed and outcome.reason is ProbeReason.OK
    url, kwargs = http.requests[0]
    assert url == "https://api.box.com/2.0/users/me"
    assert kwargs["headers"] == {"Authorization": "Bearer stored-access-token"}
    assert "stored-access-token" not in repr(outcome)


def test_no_token_means_not_signed_in_and_nothing_is_called():
    probe, http = _probe()
    outcome = _run(probe, {"clientId": "id", "clientSecret": "s"})
    assert not outcome.passed and outcome.reason is ProbeReason.NOT_SIGNED_IN
    assert http.requests == []


def test_a_refused_token_is_auth_refused():
    probe, _ = _probe(HttpUnauthorizedError("no", upstream_status_code=401))
    assert _run(probe).reason is ProbeReason.AUTH_REFUSED


def test_unreachable_and_upstream_errors():
    assert _run(_probe(HttpNetworkError("down"))[0]).reason is ProbeReason.UNREACHABLE
    outcome = _run(_probe(HttpServerError("boom", upstream_status_code=503))[0])
    assert outcome.reason is ProbeReason.UPSTREAM_ERROR and "503" in outcome.message


def test_an_answer_without_an_account_is_not_a_pass():
    assert _run(_probe({"type": "error"})[0]).reason is ProbeReason.UPSTREAM_ERROR


def test_a_non_public_address_is_never_called():
    def deny(url: str):
        raise InvalidTokenUrlError("non-public")

    probe, http = _probe(url_check=deny)
    assert _run(probe).reason is ProbeReason.URL_NOT_ALLOWED
    assert http.requests == []


@pytest.mark.parametrize("purpose", ["read", "webhook", "write"])
def test_the_scopes_a_sign_in_asks_for_cover_every_purpose(purpose):
    assert _run(_probe()[0], expect=ProbeExpectations(purpose=purpose)).passed is True


def test_a_read_only_sign_in_cannot_read_file_bytes():
    """Box downloads need ``root_readwrite``: a ``root_readonly`` token lists files and
    answers 403 to their content, so the read purpose refuses it up front."""
    from integrations.infra.probes.box import _PURPOSE_SCOPES

    assert _PURPOSE_SCOPES["read"] == frozenset({"root_readwrite"})
    held = frozenset(["root_readonly", "manage_webhook"])
    assert _PURPOSE_SCOPES["read"] - held
    assert not (_PURPOSE_SCOPES["webhook"] - held)


# --- re-keying keeps the sign-in ------------------------------------------


@dataclass
class Ctx:
    tenant_id: str = "t1"
    user_id: str = "u1"


class Repo:
    def __init__(self, record: dict[str, Any]):
        self.record = record
        self.updates: list[dict[str, Any]] = []

    def get_by_id(self, tenant_id, integration_id):
        return self.record

    def update(self, *, tenant_id, integration_id, updates, expected_version, remove=()):
        self.updates.append({"updates": updates, "remove": remove})
        return {}

    def create_audit_record(self, audit):
        pass


class Secrets:
    def __init__(self, current: dict[str, Any]):
        self.current = current
        self.written: dict[str, Any] | None = None

    def get_secret_value(self, secret_arn, version_stage="AWSCURRENT"):
        return dict(self.current)

    def rotate_secret(self, secret_arn, new_credentials):
        self.written = new_credentials
        return "ver-2", "AWSCURRENT"


STORED = {
    **CREDENTIALS,
    "clientSecret": "old-secret",
    "refreshToken": "stored-refresh",
    "tokenExpiresAt": "2026-12-09T13:00:00+00:00",
    "authorizationUrl": "https://account.box.com/api/oauth2/authorize",
    "tokenUrl": "https://api.box.com/oauth2/token",
}


def _rotate(new: dict[str, Any]):
    record = {
        "provider": "box",
        "auth_method": "oauth2_authorization_code",
        "status": "active",
        "secret_arn": "arn:secret",
        "secret_version": "ver-1",
        "version": 1,
        "oauth_state": {"account": {"id": "1", "login": "u@example.com"}},
    }
    repo, secrets = Repo(record), Secrets(STORED)
    service = IntegrationService(
        repository=repo, secrets_gateway=secrets, event_publisher=lambda e: None
    )
    service.rotate_credentials(Ctx(), "int-1", new)
    return repo, secrets


def test_a_new_client_secret_keeps_the_tokens():
    repo, secrets = _rotate({"clientId": "id", "clientSecret": "new-secret"})
    assert secrets.written["clientSecret"] == "new-secret"
    assert secrets.written["accessToken"] == "stored-access-token"
    assert secrets.written["refreshToken"] == "stored-refresh"
    assert secrets.written["tokenExpiresAt"] == STORED["tokenExpiresAt"]
    assert "oauth_state" not in repo.updates[-1]["updates"]


def test_a_new_client_id_is_another_app_so_the_sign_in_starts_over():
    repo, secrets = _rotate({"clientId": "other-app", "clientSecret": "new-secret"})
    assert "accessToken" not in secrets.written and "refreshToken" not in secrets.written
    last = repo.updates[-1]
    assert last["updates"]["oauth_state"] is None
    assert last["remove"] == ("GSI4PK", "GSI4SK")


# ------------------------------------------------------------------- webhook signing keys

WEBHOOK_SIGNING = ProbeExpectations(purpose="webhook_signing")


def _with_keys(**keys):
    return {**CREDENTIALS, **keys}


@pytest.mark.parametrize(
    "keys",
    [
        {"webhookSigningKeyPrimary": "k1"},
        {"webhookSigningKeySecondary": "k2"},
        {"webhookSigningKeyPrimary": "k1", "webhookSigningKeySecondary": "k2"},
    ],
)
def test_a_webhook_check_passes_with_either_key_stored(keys):
    probe, _http = _probe()
    outcome = _run(probe, _with_keys(**keys), WEBHOOK_SIGNING)
    assert outcome.passed and outcome.reason is ProbeReason.OK
    assert "k1" not in repr(outcome) and "k2" not in repr(outcome)


@pytest.mark.parametrize(
    "keys", [{}, {"webhookSigningKeyPrimary": ""}, {"webhookSigningKeyPrimary": "  "}]
)
def test_a_webhook_check_fails_without_a_key_and_calls_nothing(keys):
    probe, http = _probe()
    outcome = _run(probe, _with_keys(**keys), WEBHOOK_SIGNING)
    assert not outcome.passed and outcome.reason is ProbeReason.WEBHOOK_KEY_MISSING
    assert http.requests == []


def test_a_webhook_check_needs_the_scope_to_manage_webhooks():
    probe, _http = _probe()
    credentials = _with_keys(webhookSigningKeyPrimary="k1", scopes="root_readwrite")
    outcome = _run(probe, credentials, WEBHOOK_SIGNING)
    assert outcome.reason is ProbeReason.SCOPE_MISSING and "manage_webhook" in outcome.message


def test_a_read_check_asks_for_no_key():
    probe, _http = _probe()
    assert _run(probe, CREDENTIALS, ProbeExpectations(purpose="read")).passed
