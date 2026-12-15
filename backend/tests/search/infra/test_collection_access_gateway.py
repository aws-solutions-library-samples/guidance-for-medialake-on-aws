"""The readable-collection check: a signed GET to Collections on the caller's behalf."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from infra.collection_access_gateway import (
    COLLECTIONS_ADMIN,
    COLLECTIONS_READ,
    CollectionReadability,
    identity_headers,
    readability_for,
)

from shared_utilities import service_urls
from shared_utilities.service_urls import BASE_URL_ENV

TENANT = "tnt_0000000000000001"


@pytest.fixture(autouse=True)
def base_url(monkeypatch):
    monkeypatch.setenv(BASE_URL_ENV, "https://api.example.test/v1")
    monkeypatch.setattr(service_urls, "_resolved_base_url", "", raising=False)


class _Send:
    def __init__(self, status: int = 200, error: Exception | None = None) -> None:
        self.status = status
        self.error = error
        self.calls: list[tuple[str, str, dict[str, str], float]] = []

    def __call__(self, method, url, headers, timeout):
        self.calls.append((method, url, headers, timeout))
        if self.error is not None:
            raise self.error
        return self.status


def _check(send, *, user="u-1", allowed=True, configured=True, teams=(), admin=False):
    return CollectionReadability(
        tenant_id=TENANT,
        user_id=user,
        has_permission=lambda p: (
            allowed and (p == COLLECTIONS_READ or (admin and p == COLLECTIONS_ADMIN))
        ),
        teams=teams,
        send=send,
        configured=lambda: configured,
    )


def test_a_200_is_readable():
    send = _Send(200)
    assert _check(send)("col-1") is True
    method, url, headers, _timeout = send.calls[0]
    assert method == "GET"
    assert url == "https://api.example.test/v1/collections/col-1"
    assert headers == identity_headers(TENANT, "u-1")


def test_the_call_names_the_caller_and_only_the_read_permission():
    assert identity_headers(TENANT, "u-1") == {
        "X-Source-Service": "search-service",
        "X-Tenant-ID": TENANT,
        "X-On-Behalf-Of-User": "u-1",
        "X-On-Behalf-Of-Permissions": "collections:read",
    }


@pytest.mark.parametrize("status", [403, 404, 401, 500, 502])
def test_anything_but_a_200_is_not_readable(status):
    assert _check(_Send(status))("col-1") is False


def test_a_transport_failure_is_not_readable():
    assert _check(_Send(error=TimeoutError("slow")))("col-1") is False


def test_a_positive_answer_is_cached_for_the_request():
    send = _Send(200)
    check = _check(send)
    assert check("col-1") and check("col-1")
    assert len(send.calls) == 1


def test_a_negative_answer_is_asked_again():
    send = _Send(404)
    check = _check(send)
    check("col-1")
    check("col-1")
    assert len(send.calls) == 2


def test_an_id_is_escaped_in_the_path():
    send = _Send(200)
    _check(send)("a/b?c")
    assert send.calls[0][1].endswith("/collections/a%2Fb%3Fc")


def test_a_caller_without_collections_read_is_refused_without_a_call():
    send = _Send(200)
    assert _check(send, allowed=False)("col-1") is False
    assert send.calls == []


@pytest.mark.parametrize("user", [None, "", "  "])
def test_no_human_caller_is_refused_without_a_call(user):
    send = _Send(200)
    assert _check(send, user=user)("col-1") is False
    assert send.calls == []


def test_no_api_base_is_refused_without_a_call():
    send = _Send(200)
    assert _check(send, configured=False)("col-1") is False
    assert send.calls == []


def test_the_default_sender_signs_through_the_shared_helper():
    response = MagicMock(status_code=200)
    with patch("infra.sigv4.signed_request", return_value=response) as signed:
        check = CollectionReadability(
            tenant_id=TENANT, user_id="u-1", has_permission=lambda _p: True
        )
        assert check("col-1") is True
    args, kwargs = signed.call_args
    assert args[0] == "GET" and args[1].endswith("/collections/col-1")
    assert kwargs["headers"]["X-On-Behalf-Of-User"] == "u-1"


def test_readability_for_takes_the_request_context():
    ctx = MagicMock(tenant_id=TENANT, user_id="u-9")
    ctx.has_permission.return_value = False
    check = readability_for(ctx)
    assert check("col-1") is False
    ctx.has_permission.assert_called_with(COLLECTIONS_READ)


def test_the_call_relays_the_callers_teams():
    send = _Send(200)
    assert _check(send, teams=["team-a", "team-b"])("col-1") is True
    headers = send.calls[0][2]
    assert headers["X-On-Behalf-Of-Teams"] == "team-a,team-b"
    assert "X-On-Behalf-Of-Admin" not in headers


def test_the_call_relays_a_tenant_admin():
    send = _Send(200)
    assert _check(send, admin=True)("col-1") is True
    headers = send.calls[0][2]
    assert headers["X-On-Behalf-Of-Admin"] == "true"
    assert "X-On-Behalf-Of-Teams" not in headers
    assert headers["X-On-Behalf-Of-Permissions"] == "collections:read"


def test_a_caller_with_no_teams_and_no_admin_relays_neither():
    send = _Send(404)
    assert _check(send)("col-1") is False
    headers = send.calls[0][2]
    assert "X-On-Behalf-Of-Teams" not in headers and "X-On-Behalf-Of-Admin" not in headers


def test_unsafe_team_ids_are_not_relayed():
    headers = identity_headers(TENANT, "u-1", teams=["team-a", "a,b", "", "x y"])
    assert headers["X-On-Behalf-Of-Teams"] == "team-a"


def test_readability_for_relays_the_request_contexts_teams_and_admin():
    ctx = MagicMock(tenant_id=TENANT, user_id="u-9", teams=["team-z"])
    ctx.has_permission.return_value = True
    with patch("infra.sigv4.signed_request", return_value=MagicMock(status_code=200)) as signed:
        assert readability_for(ctx)("col-1") is True
    headers = signed.call_args.kwargs["headers"]
    assert headers["X-On-Behalf-Of-Teams"] == "team-z"
    assert headers["X-On-Behalf-Of-Admin"] == "true"
