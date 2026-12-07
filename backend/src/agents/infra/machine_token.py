"""A machine token for ToolRegistry's gateway reads.

The registration scan and the health probe list a target's tools through the
internal gateway, whose inbound authorizer accepts the agents runtime machine
client. The worker exchanges that client's credentials for a token on
first use, keeps it in memory until shortly before it expires, and never logs
it. The client secret is read by ARN; only the ARN is configuration.

Interim binding: a later step retires the ``agents-runtime`` identity, and this
moves to the principal that step settles.
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

import boto3

_REFRESH_MARGIN_SECONDS = 120


def _client_credentials(token_url: str, client_id: str, secret: str, scope: str) -> dict[str, Any]:
    form = {"grant_type": "client_credentials", **({"scope": scope} if scope else {})}
    basic = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
    request = urllib.request.Request(  # noqa: S310 — the token URL is our own Cognito domain
        token_url,
        data=urllib.parse.urlencode(form).encode(),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": f"Basic {basic}",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
        return json.loads(response.read())


def _secret_value(secret_arn: str) -> str:
    return boto3.client("secretsmanager").get_secret_value(SecretId=secret_arn)["SecretString"]


class MachineToken:
    def __init__(
        self,
        *,
        client_id: str | None = None,
        secret_arn: str | None = None,
        token_url: str | None = None,
        scope: str | None = None,
        fetch_secret: Callable[[str], str] = _secret_value,
        exchange: Callable[[str, str, str, str], dict[str, Any]] = _client_credentials,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client_id = client_id or os.environ.get("AGENTS_RUNTIME_CLIENT_ID", "")
        self._secret_arn = secret_arn or os.environ.get("AGENTS_RUNTIME_CLIENT_SECRET_ARN", "")
        self._token_url = token_url or os.environ.get("AGENTS_TOKEN_URL", "")
        self._scope = (
            scope if scope is not None else os.environ.get("AGENTS_RUNTIME_TOKEN_SCOPE", "")
        )
        self._fetch_secret = fetch_secret
        self._exchange = exchange
        self._clock = clock
        self._lock = threading.Lock()
        self._secret: str | None = None
        self._token: str | None = None
        self._expires_at = 0.0

    def __call__(self) -> str:
        with self._lock:
            if self._token and self._clock() < self._expires_at - _REFRESH_MARGIN_SECONDS:
                return self._token
            if not (self._client_id and self._secret_arn and self._token_url):
                raise RuntimeError("the machine client is not configured")
            if self._secret is None:
                self._secret = self._fetch_secret(self._secret_arn)
            answer = self._exchange(self._token_url, self._client_id, self._secret, self._scope)
            self._token = str(answer["access_token"])
            self._expires_at = self._clock() + float(answer.get("expires_in", 3600))
            return self._token
