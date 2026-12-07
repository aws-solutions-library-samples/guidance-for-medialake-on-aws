"""Verify a service caller's signed identity at STS (signed service identity).

API Gateway does not verify SigV4 on a CUSTOM-authorized method and gives a
REQUEST authorizer no ``identity.userArn``, so the request's own signature proves
nothing here. A service caller therefore sends ``X-ML-Identity-Proof``: the query
string of a presigned ``sts:GetCallerIdentity`` request whose signature covers an
``x-ml-audience`` header (``shared_utilities.identity_proof`` mints it). This
module redeems it: it rebuilds the request against the STS endpoint named by the
proof's own credential scope, adds the audience header with the host THIS API was
reached on, and lets STS check the signature. STS answers with the caller's ARN —
the only statement about the caller this authorizer trusts.

What the checks are for:

* the query must be exactly a ``GetCallerIdentity`` presign (no other action,
  no extra parameters, ``SignedHeaders`` exactly ``host;x-ml-audience``), so a
  proof cannot be bent into a request for anything else;
* the STS host is built here from a validated region, never taken from the
  caller, so the authorizer cannot be pointed at an arbitrary URL;
* the audience is supplied here, so a proof minted for another API endpoint
  fails at STS on signature mismatch;
* ``X-Amz-Expires`` is capped at :data:`MAX_EXPIRES_S` and the validity window is
  checked locally before any network call;
* only an ``assumed-role`` ARN is accepted: every platform caller runs as a role.

A verified proof is cached until it expires, so a caller pays the STS round trip
once per proof (callers reuse a proof for several minutes), not once per request.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qsl

from aws_lambda_powertools import Logger

from models import InvalidSignatureError

logger = Logger(child=True)

__all__ = [
    "AUDIENCE_HEADER",
    "IDENTITY_PROOF_HEADER",
    "MAX_EXPIRES_S",
    "IdentityProofVerifier",
    "IdentityProofUnavailableError",
    "VerifiedCaller",
    "caller_from_arn",
]

IDENTITY_PROOF_HEADER = "X-ML-Identity-Proof"
AUDIENCE_HEADER = "x-ml-audience"
#: Longest validity a proof may claim — exactly what every minter issues (300 s).
#: A proof is a bearer credential for the API host it names until it expires, so
#: the window is kept to the minters' own and no longer.
MAX_EXPIRES_S = 300
#: Tolerated difference between the caller's clock and this one.
CLOCK_SKEW_S = 300
#: Upper bound on the proof's size — a session token is the bulk of it.
MAX_PROOF_BYTES = 6144

_REQUIRED = {
    "Action": "GetCallerIdentity",
    "Version": "2011-06-15",
    "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
    "X-Amz-SignedHeaders": "host;x-ml-audience",
}
_ALLOWED_KEYS = frozenset(
    {
        *_REQUIRED,
        "X-Amz-Credential",
        "X-Amz-Date",
        "X-Amz-Expires",
        "X-Amz-Signature",
        "X-Amz-Security-Token",
    }
)
_REGION = re.compile(r"^[a-z]{2}(?:-[a-z]+)+-\d{1,2}$")
_CREDENTIAL = re.compile(
    r"^(?P<akid>[A-Z0-9]{16,128})/(?P<date>\d{8})/(?P<region>[a-z0-9-]{4,32})/sts/aws4_request$"
)
_AMZ_DATE = re.compile(r"^\d{8}T\d{6}Z$")
_SIGNATURE = re.compile(r"^[0-9a-f]{64}$")
_AUDIENCE = re.compile(r"^[a-z0-9.-]{1,253}$")
_ASSUMED_ROLE_ARN = re.compile(
    r"^arn:(?P<partition>aws[a-z-]*):sts::(?P<account>\d{12}):assumed-role/"
    r"(?P<role>[\w+=,.@-]{1,64})/(?P<session>[\w+=,.@-]{1,64})$"
)


class IdentityProofUnavailableError(InvalidSignatureError):
    """STS could not be reached to redeem a proof — fail closed, but say why."""


@dataclass(frozen=True)
class VerifiedCaller:
    """Who signed the proof, as STS reported it."""

    account_id: str
    arn: str
    role_name: str
    session_name: str

    @property
    def role_arn(self) -> str:
        """The IAM role ARN (path dropped: STS does not report it)."""
        return f"arn:aws:iam::{self.account_id}:role/{self.role_name}"


def caller_from_arn(arn: str) -> VerifiedCaller:
    """A :class:`VerifiedCaller` from an STS ``assumed-role`` ARN, or raise."""
    match = _ASSUMED_ROLE_ARN.match(arn or "")
    if match is None:
        raise InvalidSignatureError("service callers must present an assumed-role identity")
    return VerifiedCaller(
        account_id=match.group("account"),
        arn=arn,
        role_name=match.group("role"),
        session_name=match.group("session"),
    )


Fetch = Callable[[str, dict[str, str], float], tuple[int, bytes]]


def _urllib_fetch(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - host built here
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read() or b""


class IdentityProofVerifier:
    """Redeem ``X-ML-Identity-Proof`` values at STS, with a validity-bound cache."""

    def __init__(
        self,
        *,
        fetch: Fetch | None = None,
        clock: Callable[[], float] = time.time,
        timeout_s: float = 3.0,
        cache_max: int = 4096,
    ) -> None:
        self._fetch = fetch or _urllib_fetch
        self._clock = clock
        self._timeout_s = timeout_s
        self._cache_max = cache_max
        self._cache: dict[str, tuple[VerifiedCaller, float]] = {}
        self._lock = threading.Lock()

    def verify(self, proof: str, *, audience: str) -> VerifiedCaller:
        """The caller behind ``proof``, verified by STS for ``audience``.

        Raises:
            InvalidSignatureError: The proof is malformed, expired, for another
                audience, or rejected by STS.
            IdentityProofUnavailableError: STS could not be reached.
        """
        audience = (audience or "").strip().lower()
        if not _AUDIENCE.match(audience):
            raise InvalidSignatureError("the request carries no usable Host for the identity proof")
        proof = (proof or "").strip()
        if not proof:
            raise InvalidSignatureError("a signed service identity is required")
        if len(proof) > MAX_PROOF_BYTES:
            raise InvalidSignatureError("identity proof is too large")
        region, expires_at = self._validate(proof)

        key = hashlib.sha256(f"{audience}\n{proof}".encode()).hexdigest()
        now = self._clock()
        with self._lock:
            hit = self._cache.get(key)
        if hit is not None and hit[1] > now:
            return hit[0]

        caller = self._redeem(proof, region=region, audience=audience)
        with self._lock:
            if len(self._cache) >= self._cache_max:
                self._cache.clear()
            self._cache[key] = (caller, expires_at)
        return caller

    # ------------------------------------------------------------------ #

    def _validate(self, proof: str) -> tuple[str, float]:
        """Shape and validity-window checks; returns ``(region, expires_at)``."""
        try:
            pairs = parse_qsl(proof, keep_blank_values=True, strict_parsing=True)
        except ValueError as exc:
            raise InvalidSignatureError("identity proof is not a query string") from exc
        params: dict[str, str] = {}
        for name, value in pairs:
            if name in params:
                raise InvalidSignatureError(f"identity proof repeats {name}")
            if name not in _ALLOWED_KEYS:
                raise InvalidSignatureError(
                    f"identity proof carries an unexpected parameter {name}"
                )
            params[name] = value
        for name, expected in _REQUIRED.items():
            if params.get(name) != expected:
                raise InvalidSignatureError(f"identity proof {name} must be {expected}")

        credential = _CREDENTIAL.match(params.get("X-Amz-Credential", ""))
        if credential is None:
            raise InvalidSignatureError("identity proof has a malformed credential scope")
        region = credential.group("region")
        if not _REGION.match(region):
            raise InvalidSignatureError("identity proof names an invalid region")
        amz_date = params.get("X-Amz-Date", "")
        if not _AMZ_DATE.match(amz_date) or not amz_date.startswith(credential.group("date")):
            raise InvalidSignatureError("identity proof has a malformed X-Amz-Date")
        if not _SIGNATURE.match(params.get("X-Amz-Signature", "")):
            raise InvalidSignatureError("identity proof has a malformed signature")
        try:
            expires = int(params.get("X-Amz-Expires", ""))
        except ValueError as exc:
            raise InvalidSignatureError("identity proof has a malformed X-Amz-Expires") from exc
        if not 1 <= expires <= MAX_EXPIRES_S:
            raise InvalidSignatureError(f"identity proof may be valid for at most {MAX_EXPIRES_S}s")

        signed_at = datetime.strptime(amz_date, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC).timestamp()
        now = self._clock()
        if signed_at - CLOCK_SKEW_S > now:
            raise InvalidSignatureError("identity proof is dated in the future")
        expires_at = signed_at + expires
        if now >= expires_at:
            raise InvalidSignatureError("identity proof has expired")
        return region, expires_at

    def _redeem(self, proof: str, *, region: str, audience: str) -> VerifiedCaller:
        url = f"https://sts.{region}.amazonaws.com/?{proof}"
        headers = {AUDIENCE_HEADER: audience, "Accept": "application/json"}
        status, body = 0, b""
        for attempt in range(2):
            try:
                status, body = self._fetch(url, headers, self._timeout_s)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt == 1:
                    logger.error(
                        "STS unreachable while verifying an identity proof",
                        extra={"region": region, "error": type(exc).__name__},
                    )
                    raise IdentityProofUnavailableError("identity could not be verified") from exc
                continue
            if status < 500:
                break
        if status >= 500 or status == 0:
            raise IdentityProofUnavailableError("identity could not be verified")
        if status != 200:
            logger.warning(
                "STS rejected an identity proof",
                extra={"region": region, "status": status, "audience": audience},
            )
            raise InvalidSignatureError("identity proof was rejected")
        arn, account = _parse_identity(body)
        caller = caller_from_arn(arn)
        if caller.account_id != account:
            raise InvalidSignatureError("identity proof account mismatch")
        return caller


def _parse_identity(body: bytes) -> tuple[str, str]:
    """``(Arn, Account)`` from STS's JSON (``Accept: application/json``) or XML answer."""
    text = body.decode("utf-8", errors="replace")
    try:
        doc = json.loads(text)
        result = doc["GetCallerIdentityResponse"]["GetCallerIdentityResult"]
        return str(result["Arn"]), str(result["Account"])
    except (ValueError, KeyError, TypeError):
        pass
    arn = re.search(r"<Arn>([^<]+)</Arn>", text)
    account = re.search(r"<Account>(\d{12})</Account>", text)
    if arn and account:
        return arn.group(1), account.group(1)
    raise InvalidSignatureError("STS returned an unreadable identity")
