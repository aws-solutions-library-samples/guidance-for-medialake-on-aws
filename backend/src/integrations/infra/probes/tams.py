"""TAMS connection probe: a token grant, its scopes, and one ``GET /service``.

Contacts only the ``tokenUrl`` and ``endpoint`` stored in the integration's own secret,
both re-checked against the SSRF rules at test time, with redirects refused. The
client secret goes only to ``tokenUrl`` and the token only to ``endpoint``; neither is
logged or returned. The token request asks for the scopes configured in the secret
(the request the connector worker makes), then the granted scopes are checked against
the caller's expectation. At most about 12 seconds in total and no retries.

The secret parsing and the scope rules are ``shared_utilities.tams``'s, the ones the
TAMS connector worker applies at cut time.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from domain.probes import (
    CheckName,
    CheckStatus,
    ProbeExpectations,
    ProbeFacts,
    ProbeKey,
    ProbeOutcome,
    ProbeReason,
    checks_until,
)
from domain.validation import InvalidTokenUrlError, validate_ssrf_url

from shared_utilities.http_client import RETRY_DISABLED, HttpClient, HttpClientConfig
from shared_utilities.http_exceptions import (
    HttpBadRequestError,
    HttpClientError,
    HttpNetworkError,
    HttpNotFoundError,
    HttpTimeoutError,
    HttpUnauthorizedError,
)
from shared_utilities.tams import (
    ADMIN_SCOPE,
    READ_SCOPES,
    WEBHOOK_SCOPES,
    WRITE_SCOPES,
    CognitoTokenProvider,
    StaticTokenProvider,
    TamsAuthenticationError,
    TamsCredentialsError,
    TamsHttpClient,
    TamsHttpClientConfig,
    TamsResponseError,
    scope_problem,
    store_host,
    tams_config_from_credentials,
)

#: Per-request connect and read timeout. ``requests`` timeouts are per phase, not
#: total, so the deadline check between steps is what bounds the whole run. 5 s, not
#: less: a store idle for a few minutes answered its first ``GET /service`` in over 2 s
#: on a test deployment, and a probe that fails a cold but healthy store refuses a good write
#: integration.
REQUEST_TIMEOUT_SECONDS = 5
#: A network step that would start with less than this left is not started.
MIN_STEP_SECONDS = 0.5

ORDER = (
    CheckName.CREDENTIAL_COMPLETE,
    CheckName.URLS_ALLOWED,
    CheckName.CONFIGURED_SCOPES,
    CheckName.TOKEN_GRANTED,
    CheckName.GRANTED_SCOPES,
    CheckName.SERVICE_REACHABLE,
)

#: OAuth ``error`` codes that mean the client credentials were refused.
_AUTH_ERRORS = frozenset({"invalid_client", "unauthorized_client", "invalid_grant"})

HttpFactory = Callable[[str, str], HttpClient]


def _http_client(service_name: str, base_url: str) -> HttpClient:
    return HttpClient(
        HttpClientConfig(
            service_name=service_name,
            base_url=base_url,
            timeout_seconds=REQUEST_TIMEOUT_SECONDS,
            retry_policy=RETRY_DISABLED,
            propagate_context=False,
            follow_redirects=False,
        )
    )


class _Failed(Exception):
    """One check failed; ends the run with ``reason`` and ``message``."""

    def __init__(self, check: CheckName, reason: ProbeReason, message: str) -> None:
        super().__init__(message)
        self.check = check
        self.reason = reason
        self.message = message


#: The scopes each purpose requires. ``write`` (cut writeback) and ``webhook`` (the
#: store's webhook) are write integrations, so both refuse ``tams-api/admin``.
_PURPOSE_SCOPES = {"read": READ_SCOPES, "write": WRITE_SCOPES, "webhook": WEBHOOK_SCOPES}
_ADMIN_FORBIDDEN = frozenset({"write", "webhook"})


def _expected_scopes(expect: ProbeExpectations) -> tuple[frozenset[str], bool]:
    base = _PURPOSE_SCOPES.get(expect.purpose or "", frozenset())
    return base | expect.required_scopes, expect.purpose in _ADMIN_FORBIDDEN


def _not_https(credentials: Mapping[str, Any], field: str) -> bool:
    """Whether ``field`` is a URL field holding a non-empty value whose scheme is not https."""
    if field not in ("endpoint", "tokenUrl") or not isinstance(credentials, Mapping):
        return False
    raw = credentials.get(field)
    if not isinstance(raw, str) or not raw.strip():
        return False
    return urlsplit(raw.strip()).scheme != "https"


def _oauth_error(error: HttpClientError) -> str:
    """Only the OAuth ``error`` code is read from an error body; nothing else is kept."""
    try:
        payload = json.loads(error.response_body or "")
    except ValueError:
        return ""
    code = payload.get("error") if isinstance(payload, dict) else None
    return code if isinstance(code, str) else ""


class TamsProbe:
    """The connection probe for TAMS store integrations."""

    name = "tams"
    keys = (ProbeKey(provider="tams", type="storage_connector"),)

    def __init__(
        self,
        *,
        http_factory: HttpFactory = _http_client,
        url_check: Callable[[str], Any] = validate_ssrf_url,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = http_factory
        self._url_check = url_check
        self._clock = clock

    def endpoint_host(self, credentials: Mapping[str, Any]) -> str | None:
        endpoint = credentials.get("endpoint") if isinstance(credentials, Mapping) else None
        if not isinstance(endpoint, str):
            return None
        try:
            return store_host(endpoint)
        except ValueError:
            return None

    def run(
        self,
        credentials: Mapping[str, Any],
        expect: ProbeExpectations,
        deadline: float,
    ) -> ProbeOutcome:
        results: dict[CheckName, CheckStatus] = {}
        facts: dict[str, Any] = {}
        try:
            self._steps(credentials, expect, deadline, results, facts)
        except _Failed as failed:
            results[failed.check] = CheckStatus.FAILED
            return ProbeOutcome(
                passed=False,
                reason=failed.reason,
                message=failed.message,
                checks=checks_until(ORDER, results),
                facts=ProbeFacts(**facts),
            )
        return ProbeOutcome(
            passed=True,
            reason=ProbeReason.OK,
            message=("The token endpoint granted a token and the store answered GET /service"),
            checks=checks_until(ORDER, results),
            facts=ProbeFacts(**facts),
        )

    # ------------------------------------------------------------------ steps

    def _steps(
        self,
        credentials: Mapping[str, Any],
        expect: ProbeExpectations,
        deadline: float,
        results: dict[CheckName, CheckStatus],
        facts: dict[str, Any],
    ) -> None:
        config = self._complete(credentials, results)
        facts["endpoint_host"] = store_host(config.endpoint)
        facts["token_host"] = (urlsplit(config.token_url).hostname or "").lower()
        results[CheckName.CREDENTIAL_COMPLETE] = CheckStatus.PASSED

        self._allowed(config)
        results[CheckName.URLS_ALLOWED] = CheckStatus.PASSED

        required, forbid_admin = _expected_scopes(expect)
        if expect.probe_expectations:
            self._scopes(
                CheckName.CONFIGURED_SCOPES,
                frozenset(config.scope.split()),
                required,
                forbid_admin,
                "The credential's configured scopes",
            )
            results[CheckName.CONFIGURED_SCOPES] = CheckStatus.PASSED

        self._in_time(CheckName.TOKEN_GRANTED, deadline)
        grant = self._grant(config)
        facts["granted_scopes"] = sorted(grant.granted_scopes)
        results[CheckName.TOKEN_GRANTED] = CheckStatus.PASSED

        if expect.probe_expectations:
            self._scopes(
                CheckName.GRANTED_SCOPES,
                grant.granted_scopes,
                required,
                forbid_admin,
                "The granted scopes",
            )
        results[CheckName.GRANTED_SCOPES] = CheckStatus.PASSED

        self._in_time(CheckName.SERVICE_REACHABLE, deadline)
        facts["service_api_version"] = self._service(config, grant.access_token)
        results[CheckName.SERVICE_REACHABLE] = CheckStatus.PASSED

    def _complete(
        self,
        credentials: Mapping[str, Any],
        results: dict[CheckName, CheckStatus],
    ) -> TamsHttpClientConfig:
        try:
            return tams_config_from_credentials(credentials)
        except TamsCredentialsError as exc:
            if _not_https(credentials, exc.field):
                # The field is present, so the credential is complete; the URL is the
                # problem. The parser checks URLs only after every field is present.
                results[CheckName.CREDENTIAL_COMPLETE] = CheckStatus.PASSED
                raise _Failed(
                    CheckName.URLS_ALLOWED,
                    ProbeReason.URL_NOT_ALLOWED,
                    f"{exc.field} is not a public https URL",
                ) from None
            raise _Failed(
                CheckName.CREDENTIAL_COMPLETE,
                ProbeReason.CREDENTIAL_INCOMPLETE,
                f"The credential has no usable {exc.field}",
            ) from None
        except ValueError:
            raise _Failed(
                CheckName.CREDENTIAL_COMPLETE,
                ProbeReason.CREDENTIAL_INCOMPLETE,
                "The credential is incomplete",
            ) from None

    def _allowed(self, config: TamsHttpClientConfig) -> None:
        for label, url in (("tokenUrl", config.token_url), ("endpoint", config.endpoint)):
            try:
                self._url_check(url)
            except InvalidTokenUrlError as exc:
                if str(exc.message).startswith("DNS resolution"):
                    raise _Failed(
                        CheckName.URLS_ALLOWED,
                        ProbeReason.UNREACHABLE,
                        f"The {label} host could not be resolved",
                    ) from None
                raise _Failed(
                    CheckName.URLS_ALLOWED,
                    ProbeReason.URL_NOT_ALLOWED,
                    f"{label} is not a public https URL",
                ) from None

    @staticmethod
    def _scopes(
        check: CheckName,
        held: frozenset[str],
        required: frozenset[str],
        forbid_admin: bool,
        subject: str,
    ) -> None:
        problem = scope_problem(held, required=required, forbid_admin=forbid_admin)
        if problem == "admin_granted":
            raise _Failed(check, ProbeReason.ADMIN_GRANTED, f"{subject} include {ADMIN_SCOPE}")
        if problem == "scope_missing":
            missing = ", ".join(sorted(required - held))
            raise _Failed(check, ProbeReason.SCOPE_MISSING, f"{subject} lack {missing}")

    def _in_time(self, check: CheckName, deadline: float) -> None:
        if deadline - self._clock() < MIN_STEP_SECONDS:
            raise _Failed(check, ProbeReason.UNREACHABLE, "The connection test ran out of time")

    def _grant(self, config: TamsHttpClientConfig) -> Any:
        tokens = CognitoTokenProvider(
            token_url=config.token_url,
            client_id=config.client_id,
            client_secret=config.client_secret,
            scope=config.scope,
            http_client=self._http("tams-probe-token", config.token_url),
        )
        check = CheckName.TOKEN_GRANTED
        try:
            return tokens.fetch_grant()
        except (HttpBadRequestError, HttpUnauthorizedError) as exc:
            code = _oauth_error(exc)
            if code == "invalid_scope":
                raise _Failed(
                    check,
                    ProbeReason.SCOPE_MISSING,
                    "The token endpoint refused the requested scopes",
                ) from None
            if isinstance(exc, HttpUnauthorizedError) or code in _AUTH_ERRORS:
                raise _Failed(
                    check,
                    ProbeReason.AUTH_REFUSED,
                    "The token endpoint refused the client credentials",
                ) from None
            raise _upstream(check, "The token endpoint", exc) from None
        except (HttpNetworkError, HttpTimeoutError):
            raise _Failed(
                check, ProbeReason.UNREACHABLE, "The token endpoint could not be reached"
            ) from None
        except HttpClientError as exc:
            raise _upstream(check, "The token endpoint", exc) from None
        except (TamsAuthenticationError, ValueError):
            raise _Failed(
                check,
                ProbeReason.UPSTREAM_ERROR,
                "The token endpoint returned an unusable response",
            ) from None

    def _service(self, config: TamsHttpClientConfig, token: str) -> str:
        client = TamsHttpClient(
            config,
            http_client=self._http("tams-probe-api", config.endpoint),
            token_provider=StaticTokenProvider(token),
        )
        check = CheckName.SERVICE_REACHABLE
        try:
            return client.get_service().api_version
        except (TamsAuthenticationError, HttpUnauthorizedError):
            raise _Failed(check, ProbeReason.AUTH_REFUSED, "The store refused the token") from None
        except (HttpNotFoundError, TamsResponseError):
            raise _Failed(
                check,
                ProbeReason.NOT_A_TAMS_STORE,
                "The endpoint did not answer as a TAMS store",
            ) from None
        except (HttpNetworkError, HttpTimeoutError):
            raise _Failed(
                check, ProbeReason.UNREACHABLE, "The store could not be reached"
            ) from None
        except HttpClientError as exc:
            raise _upstream(check, "The store", exc) from None


def _upstream(check: CheckName, subject: str, exc: HttpClientError) -> _Failed:
    status = exc.upstream_status_code
    return _Failed(
        check,
        ProbeReason.UPSTREAM_ERROR,
        f"{subject} answered HTTP {status}" if status else f"{subject} failed",
    )
