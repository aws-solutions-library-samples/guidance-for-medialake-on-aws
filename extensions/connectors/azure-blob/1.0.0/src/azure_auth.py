"""Sign in to Azure from the connector's AWS role, with no stored secret (design 7.3, A.9).

```
Lambda role -> sts:GetWebIdentityToken (RS256, audience api://AzureADTokenExchange, 300 s)
            -> Entra token endpoint (client id, the AWS token as the client assertion)
            -> access token (about an hour) -> Blob REST API
```

The AWS token is asked of the *regional* STS endpoint: the operation is not on the global one.
The parameter names are those of the operation's API reference
(https://docs.aws.amazon.com/STS/latest/APIReference/API_GetWebIdentityToken.html):
``Audience`` (a list), ``SigningAlgorithm`` (``RS256`` or ``ES384``; Entra takes RS256 only),
``DurationSeconds`` (60 to 3600, default 300). The response holds ``WebIdentityToken`` and
``Expiration``. ``boto3`` has the operation as ``get_web_identity_token``; a runtime whose SDK
predates it answers a sign-in error with the code ``WEB_IDENTITY_UNSUPPORTED`` instead of
guessing a request format.

The Entra access token is kept until five minutes before it ends. A 401 from Blob Storage
calls :meth:`AzureAuth.invalidate`; the next :meth:`AzureAuth.token` asks again.

Nothing here is logged: not the AWS token, not the access token, not a response body. An error
carries a status and a code (and, for a refusal by Entra, its ``AADSTS`` number, which names a
cause and holds no secret).
"""

from __future__ import annotations

import os
import random
import threading
import time
from collections.abc import Callable
from typing import Any

from shared_utilities.copy_worker.errors import SignInLost, StoreUnavailable

#: The one audience the connector's role may ask AWS for (the type's ``identity`` block).
AUDIENCE = "api://AzureADTokenExchange"
SIGNING_ALGORITHM = "RS256"
TOKEN_SECONDS = 300
SCOPE = "https://storage.azure.com/.default"
CLIENT_ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
TOKEN_URL = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
#: A token is replaced this long before Entra says it ends.
EXPIRY_MARGIN_SECONDS = 300
TIMEOUT_SECONDS = 10
RETRY_DELAYS = (1.0, 2.0, 4.0)

# Codes a sign-in error carries (shown by ``check_setup``).
CLIENT_ID_MISSING = "CLIENT_ID_MISSING"
WEB_IDENTITY_UNSUPPORTED = "WEB_IDENTITY_UNSUPPORTED"
WEB_IDENTITY_DISABLED = "WEB_IDENTITY_DISABLED"
WEB_IDENTITY_DENIED = "WEB_IDENTITY_DENIED"
SIGN_IN_REFUSED = "SIGN_IN_REFUSED"


class SignInError(SignInLost):
    """A sign-in that cannot work as things are; ``detail`` is a short non-secret cause."""

    def __init__(self, message: str, *, status: int = 0, code: str = "", detail: str = "") -> None:
        super().__init__(message, status=status, code=code)
        self.detail = detail


def _regional_sts(region: str) -> Any:
    import boto3

    return boto3.client(
        "sts", region_name=region, endpoint_url=f"https://sts.{region}.amazonaws.com"
    )


def aws_web_identity_token(sts: Any) -> str:
    """The AWS web identity token for the Entra audience: RS256, 300 seconds."""
    call = getattr(sts, "get_web_identity_token", None)
    if call is None:
        raise SignInError(
            "This runtime's AWS SDK has no GetWebIdentityToken operation",
            code=WEB_IDENTITY_UNSUPPORTED,
        )
    try:
        answer = call(
            Audience=[AUDIENCE], SigningAlgorithm=SIGNING_ALGORITHM, DurationSeconds=TOKEN_SECONDS
        )
    except AttributeError:  # an older SDK builds the method name late
        raise SignInError(
            "This runtime's AWS SDK has no GetWebIdentityToken operation",
            code=WEB_IDENTITY_UNSUPPORTED,
        ) from None
    except Exception as exc:
        raise _aws_error(exc) from None
    token = answer.get("WebIdentityToken") if isinstance(answer, dict) else None
    if not isinstance(token, str) or not token:
        raise SignInError("AWS gave no web identity token", code=WEB_IDENTITY_DENIED)
    return token


def _aws_error(exc: Exception) -> Exception:
    """An AWS failure as a sign-in error, without the request or the response."""
    name = type(exc).__name__
    if name in ("UnknownOperationException", "UnknownServiceError", "OperationNotPageableError"):
        return SignInError(
            "This runtime's AWS SDK has no GetWebIdentityToken operation",
            code=WEB_IDENTITY_UNSUPPORTED,
        )
    response = getattr(exc, "response", None)
    error = (response or {}).get("Error", {}) if isinstance(response, dict) else {}
    code = str(error.get("Code") or "")
    status = int((response or {}).get("ResponseMetadata", {}).get("HTTPStatusCode") or 0)
    if code == "OutboundWebIdentityFederationDisabled":
        return SignInError(
            "AWS outbound identity federation is not turned on for this account",
            status=status,
            code=WEB_IDENTITY_DISABLED,
        )
    if code in ("AccessDenied", "AccessDeniedException", "UnauthorizedOperation"):
        return SignInError(
            "The connector's role may not ask AWS for a web identity token",
            status=status,
            code=WEB_IDENTITY_DENIED,
        )
    return StoreUnavailable("AWS did not give a web identity token", status=status, code=name[:80])


class AzureAuth:
    """One connector's sign-in. ``session`` has ``request(method, url, **kw)`` (a
    ``requests.Session`` or a fake); ``sts`` is a regional STS client or a factory."""

    def __init__(
        self,
        *,
        tenant_id: str,
        client_id: str | None,
        session: Any = None,
        sts: Any = None,
        region: str | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.tenant_id = tenant_id
        self.client_id = client_id
        self._session = session
        self._sts = sts
        self._region = region or os.environ.get("AWS_REGION") or "us-east-1"
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._token = ""
        self._valid_until = 0.0
        #: How many times a token was asked of Entra (tests, and the logs' one number).
        self.exchanges = 0

    def token(self) -> str:
        """An access token good for at least five more minutes."""
        with self._lock:
            if self._token and self._clock() < self._valid_until:
                return self._token
            self._token, expires_in = self._exchange()
            self.exchanges += 1
            self._valid_until = self._clock() + max(0, expires_in - EXPIRY_MARGIN_SECONDS)
            return self._token

    def invalidate(self) -> None:
        """Forget the token (Blob Storage refused it): the next call asks again."""
        with self._lock:
            self._token = ""
            self._valid_until = 0.0

    # ------------------------------------------------------------------ exchange

    def _http(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def _sts_client(self) -> Any:
        if self._sts is None:
            self._sts = _regional_sts(self._region)
        return self._sts() if callable(self._sts) else self._sts

    def _exchange(self) -> tuple[str, int]:
        if not self.client_id:
            raise SignInError("The client id has not been entered yet", code=CLIENT_ID_MISSING)
        assertion = aws_web_identity_token(self._sts_client())
        form = {
            "client_id": self.client_id,
            "scope": SCOPE,
            "grant_type": "client_credentials",
            "client_assertion_type": CLIENT_ASSERTION_TYPE,
            "client_assertion": assertion,
        }
        url = TOKEN_URL.format(tenant=self.tenant_id)
        last_status = 0
        code = ""
        for attempt in range(len(RETRY_DELAYS) + 1):
            try:
                response = self._http().request("POST", url, data=form, timeout=TIMEOUT_SECONDS)
            except Exception as exc:  # network: tried again, then unavailable
                last_status = 0
                code = type(exc).__name__
            else:
                last_status = response.status_code
                code = ""
                if response.status_code == 200:
                    return self._read(response)
                if response.status_code not in (429, 500, 502, 503, 504):
                    # Entra refused the AWS token: wrong tenant, client id, issuer, subject.
                    raise SignInError(
                        "Entra refused the sign-in",
                        status=response.status_code,
                        code=SIGN_IN_REFUSED,
                        detail=_entra_cause(response),
                    )
            if attempt < len(RETRY_DELAYS):
                self._sleep(RETRY_DELAYS[attempt] * (1 + random.random() / 2))  # noqa: S311
        raise StoreUnavailable(
            "Entra's token endpoint did not answer",
            status=last_status,
            code=code or "ENTRA_UNAVAILABLE",
        )

    @staticmethod
    def _read(response: Any) -> tuple[str, int]:
        try:
            payload = response.json()
            token = payload["access_token"]
            expires_in = int(payload.get("expires_in") or 3600)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise SignInError(
                "Entra's answer holds no token", status=200, code=SIGN_IN_REFUSED
            ) from None
        if not isinstance(token, str) or not token:
            raise SignInError("Entra's answer holds no token", status=200, code=SIGN_IN_REFUSED)
        return token, expires_in


def _entra_cause(response: Any) -> str:
    """The ``AADSTS`` number Entra names a refusal by (for example ``AADSTS70021``), or ``""``.
    Only that number is read: the body is never kept."""
    try:
        codes = response.json().get("error_codes")
        if isinstance(codes, list) and codes and isinstance(codes[0], int):
            return f"AADSTS{codes[0]}"
    except (ValueError, AttributeError, TypeError):
        pass
    return ""
