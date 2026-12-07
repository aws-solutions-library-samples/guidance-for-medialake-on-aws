"""C2 transport and the machine token for the LangGraph runtime.

The section between the two markers is the interface agent's
``fabric_run.py`` transport and machine-token code, byte for byte
(``tests/test_runtime_io.py`` checks it): the run contract's signing and the
machine client are one implementation across runtimes.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

import caller_proof

REGION = os.environ.get("AWS_REGION", "us-east-1")
API_ENDPOINT = os.environ.get("API_ENDPOINT", "").rstrip("/")
#: The service id the custom authorizer's IAM strategy authorizes the C2 calls as.
SOURCE_SERVICE = "agents-run-contract"
#: A machine token is replaced this long before it expires.
TOKEN_REFRESH_MARGIN_SECONDS = 300


# ---------------------------------------------------------------- transport

#: One caller-proof source per REST API (service-caller-proof design).
_PROOFS: dict[str, caller_proof.CallerProofSource] = {}


def _caller_proof(base_url: str, region: str) -> str:
    """This container's current proof for the API at ``base_url`` ("" if not an API URL)."""
    api_id = caller_proof.rest_api_id_of(base_url)
    if not api_id:
        return ""
    # The proof is for the API's own region's STS, which the URL names.
    host = base_url.split("//", 1)[-1].split("/", 1)[0]
    region = (
        host.split(".execute-api.", 1)[1].split(".", 1)[0] if ".execute-api." in host else region
    )
    source = _PROOFS.get(api_id)
    if source is None:
        source = caller_proof.CallerProofSource(region=region, rest_api_id=api_id)
        _PROOFS[api_id] = source
    return source.proof()


def _proof_header(base_url: str, region: str) -> dict[str, str]:
    proof = _caller_proof(base_url, region)
    return {caller_proof.PROOF_HEADER: proof} if proof else {}


class SigV4Transport:
    """POST JSON to the agents API, signed for execute-api with the container role."""

    def __init__(
        self, base_url: str = API_ENDPOINT, *, region: str = REGION, timeout: float = 15.0
    ) -> None:
        self._base = base_url.rstrip("/")
        self._region = region
        self._timeout = timeout

    def post(
        self, path: str, body: dict[str, Any], headers: dict[str, str]
    ) -> tuple[int, dict[str, Any]]:
        import boto3
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest

        if not self._base:
            raise RuntimeError("API_ENDPOINT is not set")
        from identity_proof import identity_proof_headers

        url = f"{self._base}{path}"
        data = json.dumps(body, separators=(",", ":"), default=str)
        creds = boto3.Session().get_credentials().get_frozen_credentials()
        signed = AWSRequest(
            method="POST",
            url=url,
            data=data,
            # The custom authorizer's IAM strategy verifies the identity proof (a
            # presigned sts:GetCallerIdentity) for the container role, which its tags
            # bind to this service id; the run is the tenant. A REQUEST authorizer
            # never sees the SigV4 signature itself, so without the proof the call
            # is refused once the deployment enforces signed identity.
            headers={
                "Content-Type": "application/json",
                **headers,
                "X-Source-Service": SOURCE_SERVICE,
                **identity_proof_headers(url, credentials=creds, region=self._region),
                # And the caller proof, which the authorizer pins to the run's
                # runtime role.
                **_proof_header(self._base, self._region),
            },
        )
        SigV4Auth(creds, "execute-api", self._region).add_auth(signed)
        request = urllib.request.Request(
            url, data=data.encode(), headers=dict(signed.headers), method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                return response.status, _json(response.read())
        except urllib.error.HTTPError as err:
            return err.code, _json(err.read())
        except TimeoutError:
            raise
        except urllib.error.URLError as err:
            if isinstance(getattr(err, "reason", None), TimeoutError):
                raise TimeoutError from err
            raise


def _json(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


# ---------------------------------------------------------------- machine token


class MachineTokenSource:
    """Client-credentials tokens for IAM-inbound runs (C2 context_request).

    Only IAM-inbound runtime containers hold the machine client's secret. It is
    read from Secrets Manager into memory on first use and never logged; every
    token is registered with the run's redactor by the caller.
    """

    def __init__(
        self,
        *,
        client_id: str | None = None,
        secret_arn: str | None = None,
        token_url: str | None = None,
        scope: str | None = None,
        fetch_secret: Callable[[str], str] | None = None,
        exchange: Callable[[str, str, str, str], dict[str, Any]] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client_id = client_id or os.environ.get("AGENTS_RUNTIME_CLIENT_ID", "")
        self._secret_arn = secret_arn or os.environ.get("AGENTS_RUNTIME_CLIENT_SECRET_ARN", "")
        self._token_url = token_url or os.environ.get("AGENTS_TOKEN_URL", "")
        self._scope = (
            scope if scope is not None else os.environ.get("AGENTS_RUNTIME_TOKEN_SCOPE", "")
        )
        self._fetch_secret = fetch_secret or _secret_value
        self._exchange = exchange or _client_credentials
        self._clock = clock
        self._lock = threading.Lock()
        self._secret: str | None = None
        self._token: str | None = None
        self._expires_at = 0.0

    def token(self) -> str:
        with self._lock:
            if self._token and self._clock() < self._expires_at - TOKEN_REFRESH_MARGIN_SECONDS:
                return self._token
            if not (self._client_id and self._secret_arn and self._token_url):
                raise RuntimeError("the machine client is not configured for this runtime")
            if self._secret is None:
                self._secret = self._fetch_secret(self._secret_arn)
            answer = self._exchange(self._token_url, self._client_id, self._secret, self._scope)
            self._token = str(answer["access_token"])
            self._expires_at = self._clock() + float(answer.get("expires_in", 3600))
            return self._token


def _secret_value(secret_arn: str) -> str:
    import boto3

    return boto3.client("secretsmanager", region_name=REGION).get_secret_value(SecretId=secret_arn)[
        "SecretString"
    ]


def _client_credentials(token_url: str, client_id: str, secret: str, scope: str) -> dict[str, Any]:
    import base64
    import urllib.parse

    form = {"grant_type": "client_credentials", **({"scope": scope} if scope else {})}
    basic = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
    request = urllib.request.Request(
        token_url,
        data=urllib.parse.urlencode(form).encode(),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": f"Basic {basic}",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read())
