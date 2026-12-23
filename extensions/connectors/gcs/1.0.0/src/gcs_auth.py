"""Sign in to Google from the connector's AWS role, with no stored secret (design 6.3, A.8).

```
Lambda role -> signed GetCallerIdentity request -> Google STS -> access token (1 hour)
```

Google's Security Token Service accepts an AWS request that the caller signed but did not
send (``GetCallerIdentity``), asks AWS whether the signature is real, and trades it for an
access token for the workload identity pool the customer's template made (``medialake-{s}``,
provider ``aws``, a condition that names this connector's role only). The request is signed
with the role's own credentials and carries ``x-goog-cloud-target-resource`` (the pool
provider) as a signed header, so the subject token is good for that one pool.

The token is cached until five minutes before it ends. A 401 from the Storage API calls
:meth:`GcsAuth.invalidate`; the next :meth:`GcsAuth.token` asks again.

Nothing here is logged: not the signed request, not the subject token, not the access token.
An error carries a code and a status, never a body.
"""

from __future__ import annotations

import json
import logging
import os
import random
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from shared_utilities.copy_worker.errors import SignInLost, StoreUnavailable

STS_URL = "https://sts.googleapis.com/v1/token"
SCOPE = "https://www.googleapis.com/auth/devstorage.read_only"
GRANT_TYPE = "urn:ietf:params:oauth:grant-type:token-exchange"
REQUESTED_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:access_token"
SUBJECT_TOKEN_TYPE = "urn:ietf:params:aws:token-type:aws4_request"
#: A token is replaced this long before Google says it ends.
EXPIRY_MARGIN_SECONDS = 300
TIMEOUT_SECONDS = 10
RETRY_DELAYS = (1.0, 2.0, 4.0)


#: The id of the AWS provider in the customer's pool: the customer's Terraform makes it under
#: this name (``customer/main.tf``), and a test keeps the two equal. Google requires 4 to 32
#: characters of lowercase letters, digits and hyphens; a first live run refused ``aws``.
POOL_PROVIDER_ID = "medialake-aws"


def pool_provider_audience(project_number: str, short_id: str) -> str:
    """The sign-in audience: the customer's pool provider (design A.8)."""
    return (
        f"//iam.googleapis.com/projects/{project_number}/locations/global/"
        f"workloadIdentityPools/medialake-{short_id}/providers/{POOL_PROVIDER_ID}"
    )


def aws_subject_token(credentials: Any, region: str, audience: str) -> str:
    """Google's AWS subject token: the URL-encoded JSON of a signed ``GetCallerIdentity``
    request (its URL, method and signed headers), made with ``credentials`` (botocore
    frozen credentials). ``audience`` is signed in as ``x-goog-cloud-target-resource``."""
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest

    url = f"https://sts.{region}.amazonaws.com?Action=GetCallerIdentity&Version=2011-06-15"
    request = AWSRequest(method="POST", url=url, headers={"x-goog-cloud-target-resource": audience})
    # botocore logs the canonical request, the session token and the signature at DEBUG.
    # Nothing signed may reach a log, so its signing logger is raised for this call.
    signing_log = logging.getLogger("botocore.auth")
    previous = signing_log.level
    signing_log.setLevel(logging.WARNING)
    try:
        SigV4Auth(credentials, "sts", region).add_auth(request)
    finally:
        signing_log.setLevel(previous)
    headers = {key.lower(): value for key, value in request.headers.items()}
    # Google's own spelling of the keys: ``Authorization`` capitalised, the rest lower case.
    wanted = (
        ("Authorization", "authorization"),
        ("x-amz-date", "x-amz-date"),
        ("x-amz-security-token", "x-amz-security-token"),
        ("x-goog-cloud-target-resource", "x-goog-cloud-target-resource"),
    )
    entries = [{"key": "host", "value": f"sts.{region}.amazonaws.com"}]
    entries += [{"key": key, "value": headers[found]} for key, found in wanted if found in headers]
    document = {"url": url, "method": "POST", "headers": entries}
    return quote(json.dumps(document, separators=(",", ":")), safe="")


def _default_credentials() -> Any:
    import boto3

    return boto3.Session().get_credentials().get_frozen_credentials()


class GcsAuth:
    """The connector's Google access token, signed in for and cached."""

    def __init__(
        self,
        *,
        project_number: str,
        short_id: str,
        session: Any = None,
        credentials: Callable[[], Any] | None = None,
        region: str | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.audience = pool_provider_audience(project_number, short_id)
        self._session = session
        self._credentials = credentials or _default_credentials
        self._region = region or os.environ.get("AWS_REGION") or "us-east-1"
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._token = ""
        self._valid_until = 0.0
        #: How many times a token was asked of Google (tests, and the logs' one number).
        self.exchanges = 0

    def token(self) -> str:
        """A token good for at least five more minutes."""
        with self._lock:
            if self._token and self._clock() < self._valid_until:
                return self._token
            self._token, expires_in = self._exchange()
            self.exchanges += 1
            self._valid_until = self._clock() + max(0, expires_in - EXPIRY_MARGIN_SECONDS)
            return self._token

    def invalidate(self) -> None:
        """Forget the token (the Storage API refused it): the next call asks again."""
        with self._lock:
            self._token = ""
            self._valid_until = 0.0

    # ------------------------------------------------------------------ exchange

    def _http(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def _exchange(self) -> tuple[str, int]:
        subject = aws_subject_token(self._credentials(), self._region, self.audience)
        body = {
            "grant_type": GRANT_TYPE,
            "audience": self.audience,
            "scope": SCOPE,
            "requested_token_type": REQUESTED_TOKEN_TYPE,
            "subject_token_type": SUBJECT_TOKEN_TYPE,
            "subject_token": subject,
        }
        last_status = 0
        for attempt in range(len(RETRY_DELAYS) + 1):
            try:
                response = self._http().request("POST", STS_URL, json=body, timeout=TIMEOUT_SECONDS)
            except Exception as exc:  # network: tried again, then unavailable
                last_status = 0
                code = type(exc).__name__
            else:
                last_status = response.status_code
                code = ""
                if response.status_code == 200:
                    return self._read(response)
                if response.status_code not in (429, 500, 502, 503, 504):
                    # Google refused the AWS request: wrong pool, provider or condition.
                    raise SignInLost(
                        "Google refused the sign-in",
                        status=response.status_code,
                        code="SIGN_IN_REFUSED",
                    )
            if attempt < len(RETRY_DELAYS):
                self._sleep(RETRY_DELAYS[attempt] * (1 + random.random() / 2))  # noqa: S311
        raise StoreUnavailable(
            "Google's token service did not answer",
            status=last_status,
            code=code or "STS_UNAVAILABLE",
        )

    @staticmethod
    def _read(response: Any) -> tuple[str, int]:
        try:
            payload = response.json()
            token = payload["access_token"]
            expires_in = int(payload.get("expires_in") or 3600)
        except (ValueError, KeyError, TypeError):
            raise SignInLost(
                "Google's answer holds no token", status=200, code="SIGN_IN_REFUSED"
            ) from None
        if not isinstance(token, str) or not token:
            raise SignInLost("Google's answer holds no token", status=200, code="SIGN_IN_REFUSED")
        return token, expires_in
