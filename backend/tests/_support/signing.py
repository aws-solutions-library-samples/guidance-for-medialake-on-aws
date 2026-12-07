"""A recording stand-in for ``shared_utilities.service_signing.sign_platform_request``.

Service clients sign every platform call with ``sign_platform_request`` (identity proof
+ SigV4, signed service identity). Tests that exercise a client's outcome
mapping — not botocore — replace it with :class:`RecordingSigner`, which snapshots the
request exactly as it was handed over for signing (so "this header is inside the
signature" is asserted against what the signer saw) and then stamps fake proof and
``Authorization`` headers the way the real one would.

Patch the name where the client looks it up: the client module's attribute when it
imports the function at module level, otherwise
``shared_utilities.service_signing.sign_platform_request`` (function-local imports
resolve it at call time).
"""

from __future__ import annotations

from typing import Any

FAKE_PROOF = "Action=GetCallerIdentity&Version=2011-06-15&X-Amz-Signature=test"
FAKE_AUTHORIZATION = "AWS4-HMAC-SHA256 Credential=AKIATEST/20261007/us-east-1/execute-api"


class RecordingSigner:
    """Records each signing call; behaves like ``sign_platform_request``."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, request: Any, *, credentials: Any = None, region: str | None = None):
        self.calls.append(
            {
                "method": request.method,
                "url": request.url,
                "headers": dict(request.headers.items()),
                "region": region,
                "credentials": credentials,
            }
        )
        request.headers["X-ML-Identity-Proof"] = FAKE_PROOF
        request.headers["Authorization"] = FAKE_AUTHORIZATION
        return request

    @property
    def last(self) -> dict[str, Any]:
        assert self.calls, "nothing was signed"
        return self.calls[-1]
