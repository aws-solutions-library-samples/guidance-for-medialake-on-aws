"""Run a domain's deep dependency check on demand, over SigV4.

The self-test answers the one question CloudWatch cannot: **is this deploy
broken?** A Lambda with zero invocations and zero errors is indistinguishable by
metrics from a healthy one, so a domain that nothing has called since a bad
deployment reads as quiet rather than dead. Calling its ``/{domain}/health`` route
proves the route resolved, the authorizer accepted the credential, every import in
the deployment package resolved (catching a bad layer ARN, a missing module, or a
wrong handler path), the runtime initialised including module-level environment
reads, the ENI attached, and the function returned inside its timeout.

**Why this proxies rather than reimplementing the checks.** The checks have to run
*inside* the domain's own function to prove anything about that function's package,
layers, role and network placement. A check executed here would only ever prove
things about this Lambda.

**Why SigV4 and not a public endpoint.** No health surface is exposed
unauthenticated. This call originates inside the account, so it signs with the
execution role exactly as the existing internal service-to-service routes do; the
IAM grant is ``execute-api:Invoke`` scoped to ``*/health``, so this cannot be turned
into a general-purpose proxy for the rest of the API by changing a string.

**A domain with no health route reports ``unknown``, never ``healthy``.** A domain
that answers 403 or 404 here is reported as "no health endpoint" with an ``unknown``
band, which is the truthful answer — it is precisely the same reasoning that makes a
timed-out check ``unknown`` rather than green.

**A domain's REST path is not always its name.** Three services mount their API on a
path that differs from the domain name (``schema`` on ``/schemas``, ``dashboard`` on
``/dashboards``). That mapping is declared in infra, where the resource path itself is
declared, and travels here as configuration — otherwise this module would hold a
second copy that drifts the first time a stack is renamed, and the symptom would be a
healthy domain reporting ``unknown`` forever.

**This API does not self-test over its own HTTP surface.** If the request asking for
the result was answered, this runtime already demonstrably works; calling itself would
add a tautology, not evidence. It is reported as excluded rather than green, because
"we did not check" and "we checked and it passed" must not collapse into one answer.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities.health import HealthBand, resolve_band

logger = Logger(child=True)

__all__ = [
    "SELFTEST_TIMEOUT_SECONDS",
    "run_domain_selftest",
]

#: Hard ceiling on one self-test. The domain's own per-check timeout is 3 s
#: (``health_route.DEFAULT_CHECK_TIMEOUT_SECONDS``) and a handful of checks run
#: sequentially, so this leaves room for a slow-but-working domain while staying
#: well inside this API's 35 s budget — the operator gets an answer either way.
SELFTEST_TIMEOUT_SECONDS = 10


#: Domains this API does not probe over HTTP. See the module docstring.
_EXCLUDED_DOMAINS = frozenset({"platform_ops"})


def _api_base_url() -> str:
    """The deployment's own REST API base, from the environment."""
    return (os.environ.get("API_BASE_URL") or "").rstrip("/")


def _api_path(domain: str) -> str:
    """The REST resource path a domain's API is mounted on.

    Defaults to the domain name and consults ``OBSERVABILITY_DOMAIN_API_PATHS`` for
    the handful of services that differ. A malformed pair is ignored rather than
    raising: the fallback is the domain name, which is right for every other domain.
    """
    raw = os.environ.get("OBSERVABILITY_DOMAIN_API_PATHS") or ""
    for pair in raw.split(","):
        name, _, path = pair.partition("=")
        if name.strip() == domain and path.strip():
            return path.strip()
    return domain


def run_domain_selftest(domain: str, *, tenant_id: str | None = None) -> dict[str, Any]:
    """Call ``GET /{domain}/health`` with SigV4 and normalise the outcome.

    Never raises. Every failure mode — unreachable, unauthorised, absent, malformed
    — is reported as a band plus a reason, because "the self-test itself errored" is
    not a useful thing to show an operator who asked whether a service works. The
    band is always ``unknown`` or worse; this function has no path that reports
    ``healthy`` without having read a ``healthy`` band from the domain itself.
    """
    started = time.monotonic()

    if domain in _EXCLUDED_DOMAINS:
        return _outcome(
            domain,
            HealthBand.UNKNOWN,
            started,
            reason=(
                f"{domain} serves this self-test — probing it through its own API "
                "would prove nothing the answered request has not already proven"
            ),
        )

    base = _api_base_url()

    if not base:
        return _outcome(
            domain,
            HealthBand.UNKNOWN,
            started,
            reason="API_BASE_URL is not configured for the observability API",
        )

    url = f"{base}/{_api_path(domain)}/health"

    try:
        from botocore.awsrequest import AWSRequest
        from botocore.session import Session

        from shared_utilities.service_signing import sign_platform_request

        headers = {"X-Source-Service": "platform-observability"}
        if tenant_id:
            headers["X-Tenant-ID"] = tenant_id

        aws_request = AWSRequest(method="GET", url=url, headers=headers)
        credentials = Session().get_credentials().get_frozen_credentials()
        sign_platform_request(
            aws_request, credentials=credentials, region=os.environ.get("AWS_REGION", "us-east-1")
        )

        request = urllib.request.Request(  # noqa: S310 - fixed https API Gateway origin
            url, headers=dict(aws_request.headers), method="GET"
        )
        with urllib.request.urlopen(request, timeout=SELFTEST_TIMEOUT_SECONDS) as response:  # noqa: S310
            body = json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        # 403 is what an unmapped route returns through the edge authorizer, and 404
        # what API Gateway returns for a path that was never deployed. Both mean the
        # same thing operationally: this domain has no self-test yet.
        if exc.code in (403, 404):
            return _outcome(
                domain,
                HealthBand.UNKNOWN,
                started,
                reason=f"{domain} does not expose a health endpoint yet",
            )
        return _outcome(
            domain, HealthBand.ERROR, started, reason=f"HTTP {exc.code} from {domain}/health"
        )
    except (urllib.error.URLError, TimeoutError) as exc:
        return _outcome(domain, HealthBand.ERROR, started, reason=f"unreachable: {exc}")
    except (ValueError, TypeError, AttributeError) as exc:
        return _outcome(domain, HealthBand.UNKNOWN, started, reason=f"malformed response: {exc}")

    data = body.get("data") or {}
    if not isinstance(data, dict) or "band" not in data:
        return _outcome(
            domain,
            HealthBand.UNKNOWN,
            started,
            reason="response carried no health band",
        )

    # resolve_band defaults to UNKNOWN for anything unrecognised, so a domain that
    # invents its own vocabulary cannot report itself green here.
    return _outcome(
        domain,
        resolve_band(data.get("band")),
        started,
        checks=data.get("checks") or [],
        cold_start=bool(data.get("coldStart", False)),
        build_version=data.get("buildVersion") or "",
    )


def _outcome(
    domain: str,
    band: HealthBand,
    started: float,
    *,
    reason: str = "",
    checks: list[Any] | None = None,
    cold_start: bool = False,
    build_version: str = "",
) -> dict[str, Any]:
    """One self-test result, shaped for the API."""
    if reason:
        logger.info("Self-test could not complete", extra={"domain": domain, "reason": reason})
    return {
        "domain": domain,
        "band": band.value,
        "latencyMs": int((time.monotonic() - started) * 1000),
        "checks": checks or [],
        "coldStart": cold_start,
        "buildVersion": build_version,
        "reason": reason,
    }
