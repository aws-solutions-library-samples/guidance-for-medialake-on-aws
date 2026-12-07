"""Caller proof: a service proves its IAM role to the custom authorizer.

On a CUSTOM (Lambda authorizer) method API Gateway does not verify a SigV4
signature, so the authorizer cannot know which role signed a service call. The
caller therefore also sends ``X-ML-Caller-Proof``: a presigned
``sts:GetCallerIdentity`` URL made with the same credentials. The authorizer
sends it to STS, which answers with the caller's ARN only when the signature is
valid. This is the pattern EKS ``aws-iam-authenticator``, Vault and Teleport use.

The proof is short-lived and bound to this API: the caller signs an
``x-ml-audience: medialake-api:{restApiId}`` header, and the verifier sends that
header, so STS refuses a proof made for anything else.

"""

from __future__ import annotations

import contextlib
import hashlib
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

#: The request header that carries the proof.
PROOF_HEADER = "X-ML-Caller-Proof"
#: The signed header that binds a proof to one API.
AUDIENCE_HEADER = "x-ml-audience"
#: The longest a proof may be valid for, and how long a caller reuses one.
MAX_EXPIRES_SECONDS = 300
REUSE_SECONDS = 240
#: Tolerated clock skew for a proof dated in the future.
FUTURE_SKEW_SECONDS = 60
MAX_PROOF_LENGTH = 4096
_CACHE_SIZE = 1024
_STS_TIMEOUT_SECONDS = 3.0

_ALLOWED_KEYS = frozenset(
    {
        "Action",
        "Version",
        "X-Amz-Algorithm",
        "X-Amz-Credential",
        "X-Amz-Date",
        "X-Amz-Expires",
        "X-Amz-SignedHeaders",
        "X-Amz-Signature",
        "X-Amz-Security-Token",
    }
)
_ASSUMED_ROLE = re.compile(r"^arn:aws[\w-]*:sts::(\d{12}):assumed-role/([^/]+)/[^/]+$")
_ARN_IN_XML = re.compile(r"<Arn>([^<]+)</Arn>")


def audience(rest_api_id: str) -> str:
    return f"medialake-api:{rest_api_id}"


class ProofRejectedError(Exception):
    """The proof is malformed, expired, for another API, or STS refused it."""


class ProofUnavailableError(Exception):
    """STS could not be asked (timeout, 5xx): a dependency fault, never a permit."""


@dataclass(frozen=True)
class ProvenCaller:
    account: str
    role_name: str
    arn: str


#: ``(url, headers) -> (status, arn or None)``.
Fetch = Callable[[str, dict[str, str]], tuple[int, str | None]]


#: One HTTPS connection pool per process: a fresh TLS handshake to STS on every
#: check was most of a proof's cost.
_POOL = None


def _sts_fetch(url: str, headers: dict[str, str]) -> tuple[int, str | None]:
    global _POOL
    import urllib3

    if _POOL is None:
        _POOL = urllib3.PoolManager(num_pools=2, maxsize=4)
    try:
        response = _POOL.request(
            "GET",
            url,
            headers=headers,
            timeout=urllib3.Timeout(total=_STS_TIMEOUT_SECONDS),
            retries=False,
        )
    except Exception as err:
        raise ProofUnavailableError("STS could not be reached") from err
    match = _ARN_IN_XML.search(response.data.decode("utf-8", "replace"))
    return response.status, match.group(1) if match else None


class SharedProofCache:
    """Verified proofs shared across processes, keyed by the proof's SHA-256.

    ``get(key)`` answers ``(expires_at, ProvenCaller)`` or None; ``put`` stores one.
    The authorizer backs it with the auth table. A fault is a cache miss.
    """

    def get(self, key: str) -> tuple[float, ProvenCaller] | None: ...

    def put(self, key: str, expires_at: float, caller: ProvenCaller) -> None: ...


class CallerProofVerifier:
    """Checks a proof's shape, runs it against STS, and caches the answer."""

    def __init__(
        self,
        *,
        region: str,
        rest_api_id: str,
        account_id: str,
        fetch: Fetch | None = None,
        clock: Callable[[], float] = time.time,
        shared: SharedProofCache | None = None,
    ) -> None:
        self._host = f"sts.{region}.amazonaws.com"
        self._scope = f"/{region}/sts/aws4_request"
        self._audience = audience(rest_api_id)
        self._account = account_id
        self._fetch = fetch or (lambda url, headers: _sts_fetch(url, headers))
        self._clock = clock
        self._shared = shared
        self._cache: OrderedDict[str, tuple[float, ProvenCaller]] = OrderedDict()
        self._lock = threading.Lock()

    def verify(self, proof: str) -> ProvenCaller:
        return self.verify_with_source(proof)[0]

    def verify_with_source(self, proof: str) -> tuple[ProvenCaller, str]:
        """``verify``, also naming where the answer came from: ``memory`` (this
        process saw the proof), ``shared`` (another process did) or ``sts``."""
        expires_at = self._check_shape(proof)
        key = hashlib.sha256(proof.encode()).hexdigest()
        now = self._clock()
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None and hit[0] > now:
                return hit[1], "memory"
        shared = self._shared_get(key, now)
        if shared is not None:
            self._remember(key, *shared)
            return shared[1], "shared"
        try:
            status, arn = self._fetch(proof, {AUDIENCE_HEADER: self._audience})
        except ProofUnavailableError:
            raise
        except Exception as err:
            raise ProofUnavailableError("STS could not be asked") from err
        if status >= 500:
            raise ProofUnavailableError(f"STS answered {status}")
        if status != 200 or not arn:
            raise ProofRejectedError(f"STS refused the proof ({status})")
        match = _ASSUMED_ROLE.match(arn)
        if not match:
            raise ProofRejectedError("the proof is not a role session")
        if self._account and match.group(1) != self._account:
            raise ProofRejectedError("the proof's role is in another account")
        caller = ProvenCaller(account=match.group(1), role_name=match.group(2), arn=arn)
        self._remember(key, expires_at, caller)
        if self._shared is not None:
            # Sharing is an optimisation only: a failed write still returns the caller.
            with contextlib.suppress(Exception):
                self._shared.put(key, expires_at, caller)
        return caller, "sts"

    def _shared_get(self, key: str, now: float) -> tuple[float, ProvenCaller] | None:
        if self._shared is None:
            return None
        try:
            hit = self._shared.get(key)
        except Exception:
            return None
        if hit is None or hit[0] <= now:
            return None
        if self._account and hit[1].account != self._account:
            return None
        return hit

    def _remember(self, key: str, expires_at: float, caller: ProvenCaller) -> None:
        with self._lock:
            self._cache[key] = (expires_at, caller)
            self._cache.move_to_end(key)
            while len(self._cache) > _CACHE_SIZE:
                self._cache.popitem(last=False)

    def _check_shape(self, proof: str) -> float:
        """Refuse anything but this region's GetCallerIdentity; answer its expiry."""
        if not proof or len(proof) > MAX_PROOF_LENGTH:
            raise ProofRejectedError("missing or oversized proof")
        parts = urlsplit(proof)
        if parts.scheme != "https" or parts.netloc != self._host or parts.path != "/":
            raise ProofRejectedError("the proof is not this region's STS endpoint")
        if parts.fragment or parts.username or parts.password:
            raise ProofRejectedError("unexpected URL parts")
        query = parse_qs(parts.query, keep_blank_values=True, strict_parsing=False)
        if set(query) - _ALLOWED_KEYS or any(len(v) != 1 for v in query.values()):
            raise ProofRejectedError("unexpected query parameters")
        q = {k: v[0] for k, v in query.items()}
        if q.get("Action") != "GetCallerIdentity" or q.get("Version") != "2011-06-15":
            raise ProofRejectedError("not GetCallerIdentity")
        if q.get("X-Amz-Algorithm") != "AWS4-HMAC-SHA256" or not q.get("X-Amz-Signature"):
            raise ProofRejectedError("not a SigV4 presigned request")
        if not q.get("X-Amz-Credential", "").endswith(self._scope):
            raise ProofRejectedError("credential scope is not this region's STS")
        signed = {h.strip().lower() for h in q.get("X-Amz-SignedHeaders", "").split(";")}
        if AUDIENCE_HEADER not in signed:
            raise ProofRejectedError("the audience is not signed")
        try:
            expires = int(q.get("X-Amz-Expires", ""))
            signed_at = (
                datetime.strptime(q.get("X-Amz-Date", ""), "%Y%m%dT%H%M%SZ")
                .replace(tzinfo=UTC)
                .timestamp()
            )
        except ValueError as err:
            raise ProofRejectedError("bad date or expiry") from err
        now = self._clock()
        if not 0 < expires <= MAX_EXPIRES_SECONDS:
            raise ProofRejectedError("expiry too long")
        if signed_at > now + FUTURE_SKEW_SECONDS or signed_at + expires < now:
            raise ProofRejectedError("the proof is expired or not yet valid")
        return signed_at + expires


def presign_caller_proof(credentials, *, region: str, rest_api_id: str) -> str:
    """A proof for ``credentials`` (botocore credentials), bound to this API."""
    from botocore.auth import SigV4QueryAuth
    from botocore.awsrequest import AWSRequest

    request = AWSRequest(
        method="GET",
        url=f"https://sts.{region}.amazonaws.com/?Action=GetCallerIdentity&Version=2011-06-15",
        headers={AUDIENCE_HEADER: audience(rest_api_id)},
    )
    SigV4QueryAuth(credentials, "sts", region, expires=MAX_EXPIRES_SECONDS).add_auth(request)
    return request.url


class CallerProofSource:
    """A caller's current proof, renewed every ``REUSE_SECONDS``."""

    def __init__(
        self,
        *,
        region: str,
        rest_api_id: str,
        credentials: Callable[[], object] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._region = region
        self._api = rest_api_id
        self._credentials = credentials or (lambda: _frozen_credentials())
        self._clock = clock
        self._lock = threading.Lock()
        self._proof = ""
        self._made_at = 0.0

    def proof(self) -> str:
        with self._lock:
            if not self._proof or self._clock() - self._made_at >= REUSE_SECONDS:
                self._proof = presign_caller_proof(
                    self._credentials(), region=self._region, rest_api_id=self._api
                )
                self._made_at = self._clock()
            return self._proof


_SOURCES: dict[tuple[str, str, str], CallerProofSource] = {}


def proof_headers(url: str, credentials=None) -> dict[str, str]:
    """``{X-ML-Caller-Proof: ...}`` for a call to the REST API in ``url``, else ``{}``.

    One proof source per API, region and access key, reused across calls in this
    process. ``credentials`` are the ones the request itself is signed with (a
    pipeline node passes its own); without them, the process's default chain.
    """
    host = urlsplit(url).netloc
    if ".execute-api." not in host:
        return {}
    api_id = host.split(".", 1)[0]
    region = host.split(".execute-api.", 1)[1].split(".", 1)[0]
    key = (api_id, region, str(getattr(credentials, "access_key", "") or ""))
    source = _SOURCES.get(key)
    if source is None:
        creds = None if credentials is None else (lambda c=credentials: _frozen(c))
        source = CallerProofSource(region=region, rest_api_id=api_id, credentials=creds)
        _SOURCES[key] = source
    return {PROOF_HEADER: source.proof()}


def add_caller_proof(request, credentials) -> None:
    """Add ``X-ML-Caller-Proof`` to a botocore ``AWSRequest`` before it is SigV4-signed.

    For a request to the Media Lake REST API only; any other host is left alone.
    ``credentials`` are the ones the request is signed with. A proof that cannot
    be made leaves the request unproven rather than failing it: the authorizer
    counts an unproven call, or refuses it once the service requires proofs.
    """
    try:
        headers = proof_headers(str(request.url), credentials=credentials)
    except Exception:
        return
    # botocore's HTTPHeaders is an email Message: assign keys, do not .update().
    for key, value in headers.items():
        request.headers[key] = value


def _frozen(credentials):
    freeze = getattr(credentials, "get_frozen_credentials", None)
    return freeze() if callable(freeze) else credentials


def _frozen_credentials():
    import boto3

    return boto3.Session().get_credentials().get_frozen_credentials()


def rest_api_id_of(api_endpoint: str) -> str:
    """``https://{id}.execute-api.{region}.amazonaws.com/v1`` -> ``{id}``."""
    host = urlsplit(api_endpoint).netloc
    return host.split(".", 1)[0] if ".execute-api." in host else ""
