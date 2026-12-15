"""Box connection probe: one ``GET /2.0/users/me`` with the stored access token.

The probe never refreshes a token (only the refresh worker does, R2.17); it reports
what the stored one can do. It contacts only the provider's fixed account address
(``domain/oauth_providers.py``), re-checked against the SSRF rules, with redirects
refused. The token goes only there, and is never logged or returned. Scopes are the
ones requested at sign-in and kept in the credential; ``users/me`` cannot show what
Box granted.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from domain.oauth_providers import BOX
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
    HttpClientError,
    HttpNetworkError,
    HttpTimeoutError,
    HttpUnauthorizedError,
)

REQUEST_TIMEOUT_SECONDS = 5
#: A network step that would start with less than this left is not started.
MIN_STEP_SECONDS = 0.5

ORDER = (
    CheckName.CREDENTIAL_COMPLETE,
    CheckName.URLS_ALLOWED,
    CheckName.CONFIGURED_SCOPES,
    CheckName.SERVICE_REACHABLE,
)

#: The Box OAuth scope each purpose needs (R2.19). Reading a file's bytes is a download,
#: which Box allows only with ``root_readwrite``.
_PURPOSE_SCOPES = {
    "read": frozenset({"root_readwrite"}),
    "webhook": frozenset({"manage_webhook"}),
    # Webhooks need the sign-in to manage them and a key to verify what Box sends.
    "webhook_signing": frozenset({"manage_webhook"}),
    "write": frozenset({"root_readwrite"}),
}

#: The credential fields that hold the two webhook signing keys (one may be empty, so a key
#: can be rotated without a gap). Only whether one is stored leaves the probe.
SIGNING_KEY_FIELDS = ("webhookSigningKeyPrimary", "webhookSigningKeySecondary")


def has_signing_key(credentials: Mapping[str, Any]) -> bool:
    """Whether at least one webhook signing key is stored (the key itself is never read out)."""
    return any(
        isinstance(credentials.get(field), str) and credentials[field].strip()
        for field in SIGNING_KEY_FIELDS
    )


HttpFactory = Callable[[str], HttpClient]


def _http_client(url: str) -> HttpClient:
    return HttpClient(
        HttpClientConfig(
            service_name="box-probe",
            base_url=url,
            timeout_seconds=REQUEST_TIMEOUT_SECONDS,
            retry_policy=RETRY_DISABLED,
            propagate_context=False,
            follow_redirects=False,
        )
    )


class BoxProbe:
    """The connection probe for Box integrations."""

    name = "box"
    keys = (ProbeKey(provider="box", type="storage_connector"),)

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

    def endpoint_host(self, credentials: Mapping[str, Any]) -> str | None:  # noqa: ARG002
        return (urlsplit(BOX.account_url).hostname or "").lower()

    def run(
        self,
        credentials: Mapping[str, Any],
        expect: ProbeExpectations,
        deadline: float,
    ) -> ProbeOutcome:
        results: dict[CheckName, CheckStatus] = {}
        facts = ProbeFacts(endpoint_host=self.endpoint_host(credentials))

        def outcome(passed: bool, reason: ProbeReason, message: str, failed: CheckName | None):
            if failed is not None:
                results[failed] = CheckStatus.FAILED
            return ProbeOutcome(
                passed=passed,
                reason=reason,
                message=message,
                checks=checks_until(ORDER, results),
                facts=facts,
            )

        token = credentials.get("accessToken") if isinstance(credentials, Mapping) else None
        if not isinstance(token, str) or not token:
            return outcome(
                False,
                ProbeReason.NOT_SIGNED_IN,
                "Nobody has signed in to Box with this integration yet",
                CheckName.CREDENTIAL_COMPLETE,
            )
        if expect.purpose == "webhook_signing" and not has_signing_key(credentials):
            return outcome(
                False,
                ProbeReason.WEBHOOK_KEY_MISSING,
                "The integration holds no webhook signing key",
                CheckName.CREDENTIAL_COMPLETE,
            )
        results[CheckName.CREDENTIAL_COMPLETE] = CheckStatus.PASSED

        try:
            self._url_check(BOX.account_url)
        except InvalidTokenUrlError as exc:
            if str(exc.message).startswith("DNS resolution"):
                return outcome(
                    False,
                    ProbeReason.UNREACHABLE,
                    "The Box address could not be resolved",
                    CheckName.URLS_ALLOWED,
                )
            return outcome(
                False,
                ProbeReason.URL_NOT_ALLOWED,
                "The Box address is not a public https URL",
                CheckName.URLS_ALLOWED,
            )
        results[CheckName.URLS_ALLOWED] = CheckStatus.PASSED

        required = _PURPOSE_SCOPES.get(expect.purpose or "", frozenset()) | expect.required_scopes
        if required:
            held = frozenset(str(credentials.get("scopes") or "").split())
            if required - held:
                return outcome(
                    False,
                    ProbeReason.SCOPE_MISSING,
                    f"The sign-in does not request {', '.join(sorted(required - held))}",
                    CheckName.CONFIGURED_SCOPES,
                )
            results[CheckName.CONFIGURED_SCOPES] = CheckStatus.PASSED

        if deadline - self._clock() < MIN_STEP_SECONDS:
            return outcome(
                False,
                ProbeReason.UNREACHABLE,
                "The connection test ran out of time",
                CheckName.SERVICE_REACHABLE,
            )
        try:
            response = self._http(BOX.account_url).get(
                "", headers={"Authorization": f"Bearer {token}"}
            )
            account = BOX.account_from(response.json())
        except HttpUnauthorizedError:
            return outcome(
                False,
                ProbeReason.AUTH_REFUSED,
                "Box refused the stored token; the user may need to sign in again",
                CheckName.SERVICE_REACHABLE,
            )
        except (HttpNetworkError, HttpTimeoutError):
            return outcome(
                False,
                ProbeReason.UNREACHABLE,
                "Box could not be reached",
                CheckName.SERVICE_REACHABLE,
            )
        except HttpClientError as exc:
            status = exc.upstream_status_code
            return outcome(
                False,
                ProbeReason.UPSTREAM_ERROR,
                f"Box answered HTTP {status}" if status else "Box failed",
                CheckName.SERVICE_REACHABLE,
            )
        except ValueError:
            return outcome(
                False,
                ProbeReason.UPSTREAM_ERROR,
                "Box answered unusably",
                CheckName.SERVICE_REACHABLE,
            )
        if account is None:
            return outcome(
                False,
                ProbeReason.UPSTREAM_ERROR,
                "Box did not say which account the token belongs to",
                CheckName.SERVICE_REACHABLE,
            )
        results[CheckName.SERVICE_REACHABLE] = CheckStatus.PASSED
        return outcome(True, ProbeReason.OK, "Box answered GET /2.0/users/me", None)
