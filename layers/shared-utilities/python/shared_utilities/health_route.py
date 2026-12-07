"""Domain self-test endpoint: ``GET /{domain}/health``.

One endpoint per domain, permission-gated, that runs **real dependency probes** and
reports what it actually checked. It answers the one question CloudWatch metrics
cannot answer for a quiet domain: *is this deployment broken?* A Lambda with zero
invocations and zero errors is indistinguishable from a healthy one, so a broken
layer reference, a missing module, a wrong handler path or an un-attachable ENI is
invisible to metrics until the first real request fails.

Three rules the implementation enforces, because breaking any of them makes the
endpoint worse than not having it:

**Never report a check that did not run.** The endpoint this replaces returned a
hardcoded ``{"dynamodb": "ok"}`` without touching DynamoDB. A false green is worse
than no signal, because a rollup propagates it faithfully.

**A check that times out is ``unknown``, never ``healthy``.** Absence of evidence
is not evidence of health, and ``unknown`` ranks below ``degraded`` so a timed-out
probe cannot outrank a real measured warning.

**Nothing polls this.** It has exactly two callers: the post-deploy smoke check
(SigV4-signed, from inside the account) and an operator pressing "Run checks". Both
are deliberate and bounded, which is why the probes can afford to be real round
trips. There is no shallow mode and no unauthenticated variant — no health surface
is exposed without a credential.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities.api_helpers import json_response
from shared_utilities.health import HealthBand, HealthCheck, worst_band
from shared_utilities.health_gauge import emit_health_gauges

logger = Logger(child=True)

__all__ = [
    "DEFAULT_CHECK_TIMEOUT_SECONDS",
    "DependencyCheck",
    "build_health_payload",
    "dynamo_table_check",
    "event_bus_check",
    "opensearch_cluster_check",
    "opensearch_index_check",
    "register_health_route",
    "run_checks",
    "s3_bucket_check",
    "ssm_parameter_check",
]

#: Per-check wall-clock budget. Deliberately short: a self-test that can hang for
#: 30 seconds is a self-test nobody will run during an incident, and the answer
#: "this dependency is too slow to answer" is itself the finding.
DEFAULT_CHECK_TIMEOUT_SECONDS = 3.0

# Module-level so the first invocation in a container reports the cold start. A
# cold-start reading matters here because import-time failures are exactly what
# this endpoint exists to catch, and they only surface on a cold start.
_COLD_START = True


@dataclass(frozen=True, slots=True)
class DependencyCheck:
    """One dependency probe.

    ``probe`` must raise on failure and return on success; its return value is
    ignored. Keep probes to cheap identity round trips (describe a table, describe
    a bus, head a bucket) — a self-test must not become a load test, and a probe
    that reads real data would make the endpoint's cost depend on tenant size.

    ``critical=False`` downgrades a failure to ``degraded`` instead of ``error``,
    for dependencies a domain can serve reads without.
    """

    id: str
    probe: Callable[[], Any]
    timeout_seconds: float = DEFAULT_CHECK_TIMEOUT_SECONDS
    critical: bool = True


def _run_one(check: DependencyCheck) -> HealthCheck:
    """Execute one probe under a hard wall-clock budget."""
    started = time.perf_counter()

    def elapsed_ms() -> int:
        return int((time.perf_counter() - started) * 1000)

    # A thread is the only way to bound a blocking boto3 call without signal
    # handling, which is unavailable off the main thread in some runtimes. On
    # timeout the worker thread is abandoned rather than killed; that is acceptable
    # because the probes are short and side-effect-free, and the Lambda invocation
    # is about to end regardless.
    #
    # Deliberately NOT ``with ThreadPoolExecutor(...)``: leaving that block calls
    # ``shutdown(wait=True)``, which blocks on the hung probe and turns the timeout
    # into a no-op — the request then waits for botocore's own retries and API
    # Gateway answers 504 instead of this check reporting ``unknown``.
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        pool.submit(check.probe).result(timeout=check.timeout_seconds)
    except FutureTimeoutError:
        return HealthCheck(
            id=check.id,
            band=HealthBand.UNKNOWN,
            latency_ms=elapsed_ms(),
            error=f"timed out after {int(check.timeout_seconds * 1000)}ms",
        )
    except Exception as exc:
        return HealthCheck(
            id=check.id,
            band=HealthBand.ERROR if check.critical else HealthBand.DEGRADED,
            latency_ms=elapsed_ms(),
            error=type(exc).__name__ + (f": {exc}" if str(exc) else ""),
        )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return HealthCheck(id=check.id, band=HealthBand.HEALTHY, latency_ms=elapsed_ms())


def run_checks(checks: tuple[DependencyCheck, ...] | list[DependencyCheck]) -> list[HealthCheck]:
    """Run every check, isolating failures so one broken probe still yields the rest.

    Checks run sequentially. Parallelising them would shorten the endpoint's
    latency, but a domain with a handful of cheap probes does not need it, and
    sequential execution keeps the failure attribution unambiguous.
    """
    return [_run_one(check) for check in checks]


def build_health_payload(
    domain: str,
    checks: list[HealthCheck],
    *,
    cold_start: bool,
    build_version: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Shape the self-test response.

    The band is the worst check band. With no checks registered the band is
    ``unknown`` rather than ``healthy``: a domain that declares no dependencies has
    told us only that its code loaded, and calling that "healthy" is the same
    overclaim this endpoint was built to remove.
    """
    band = worst_band([check.band for check in checks]) if checks else HealthBand.UNKNOWN

    payload: dict[str, Any] = {
        "domain": domain,
        "band": band.value,
        "coldStart": cold_start,
        "checks": [check.to_dict() for check in checks],
    }
    if build_version:
        payload["buildVersion"] = build_version
    if extra:
        payload.update(extra)
    return payload


def register_health_route(
    app: Any,
    *,
    domain: str,
    checks: tuple[DependencyCheck, ...] | list[DependencyCheck] = (),
    build_version_env: str = "BUILD_VERSION",
    path: str | None = None,
) -> None:
    """Register ``GET /{domain}/health`` on a Powertools resolver.

    Args:
        app: The ``APIGatewayRestResolver`` to register on.
        domain: The domain name, used in the route path and the response body.
        checks: The dependency probes to run. An empty tuple is legal but reports
            ``unknown``, which is the honest answer.
        build_version_env: Environment variable carrying the build identifier.
        path: Override the route path. Defaults to ``/{domain}/health``.

    Note:
        The route must also be registered in the edge authorizer's route table, or
        it resolves to ``NOT_FOUND`` and is denied fail-closed for every caller —
        including a platform administrator.
    """
    route = path or f"/{domain}/health"

    @app.get(route)
    def _health():  # pragma: no cover - exercised through the resolver in domain tests
        global _COLD_START
        cold_start = _COLD_START
        _COLD_START = False

        results = run_checks(checks)
        payload = build_health_payload(
            domain,
            results,
            cold_start=cold_start,
            build_version=os.environ.get(build_version_env),
        )

        # Publish what we just measured as a health gauge. The probes have already
        # run, so this is free, and it is the only way these signals reach the band
        # timeline: an OpenSearch colour or a Neptune round trip is not a metric
        # CloudWatch collects on its own, so without this the timeline would show a
        # domain whose only dependency is down as merely quiet.
        #
        # Best-effort. A failure to record the measurement must not change the
        # answer the caller gets about the measurement.
        try:
            emit_health_gauges(
                domain,
                {check.id: check.band for check in results},
                overall=payload["band"],
            )
        except Exception as exc:
            logger.warning(
                "Could not publish the health gauge",
                extra={"domain": domain, "error": str(exc)},
            )

        return json_response(payload, convert_case=False)


# ---------------------------------------------------------------------------
# Reusable probe factories
# ---------------------------------------------------------------------------


def dynamo_table_check(
    check_id: str,
    *,
    table_env: str,
    timeout_seconds: float = DEFAULT_CHECK_TIMEOUT_SECONDS,
    critical: bool = True,
) -> DependencyCheck:
    """Probe a DynamoDB table with ``describe_table``.

    ``describe_table`` is the right probe: it proves the table exists, the region is
    right and the role holds a permission on it, without reading a single item — so
    the cost is independent of table size and no tenant data is touched.

    A missing environment variable fails the check rather than skipping it. A domain
    that lost its table name is misconfigured, and silently reporting healthy is how
    that reaches production.
    """

    def probe() -> None:
        import boto3

        table_name = os.environ.get(table_env)
        if not table_name:
            raise RuntimeError(f"{table_env} is not set")
        boto3.client("dynamodb").describe_table(TableName=table_name)

    return DependencyCheck(
        id=check_id, probe=probe, timeout_seconds=timeout_seconds, critical=critical
    )


def event_bus_check(
    check_id: str = "event-bus",
    *,
    bus_env: str = "EVENT_BUS_NAME",
    timeout_seconds: float = DEFAULT_CHECK_TIMEOUT_SECONDS,
    critical: bool = True,
) -> DependencyCheck:
    """Probe the EventBridge bus with ``describe_event_bus``.

    Cross-domain communication runs entirely over the bus, so a domain that cannot
    see it can accept writes it will never be able to announce.
    """

    def probe() -> None:
        import boto3

        bus_name = os.environ.get(bus_env)
        if not bus_name:
            raise RuntimeError(f"{bus_env} is not set")
        boto3.client("events").describe_event_bus(Name=bus_name)

    return DependencyCheck(
        id=check_id, probe=probe, timeout_seconds=timeout_seconds, critical=critical
    )


def s3_bucket_check(
    check_id: str,
    *,
    bucket_env: str,
    timeout_seconds: float = DEFAULT_CHECK_TIMEOUT_SECONDS,
    critical: bool = True,
) -> DependencyCheck:
    """Probe an S3 bucket with ``head_bucket`` (existence + access, no listing)."""

    def probe() -> None:
        import boto3

        bucket = os.environ.get(bucket_env)
        if not bucket:
            raise RuntimeError(f"{bucket_env} is not set")
        boto3.client("s3").head_bucket(Bucket=bucket)

    return DependencyCheck(
        id=check_id, probe=probe, timeout_seconds=timeout_seconds, critical=critical
    )


def ssm_parameter_check(
    check_id: str,
    *,
    parameter_env: str,
    timeout_seconds: float = DEFAULT_CHECK_TIMEOUT_SECONDS,
    critical: bool = True,
) -> DependencyCheck:
    """Probe an SSM parameter with ``get_parameter``.

    For a domain whose configuration lives in Parameter Store rather than a table,
    this is the equivalent identity round trip: it proves the parameter exists, the
    name the domain was given is right, and the role can read it. ``WithDecryption``
    is deliberately off — the probe must not pull a secret value into a log-adjacent
    code path to prove a parameter is readable.

    ``parameter_env`` names the environment variable holding the parameter *path*,
    not the path itself, so the probe reads exactly what the handler reads.
    """

    def probe() -> None:
        import boto3

        parameter_name = os.environ.get(parameter_env)
        if not parameter_name:
            raise RuntimeError(f"{parameter_env} is not set")
        boto3.client("ssm").get_parameter(Name=parameter_name)

    return DependencyCheck(
        id=check_id, probe=probe, timeout_seconds=timeout_seconds, critical=critical
    )


def _opensearch_get(
    path: str,
    *,
    endpoint_env: str,
    region_env: str,
    timeout_seconds: float,
) -> dict:
    """Signed ``GET`` against the configured OpenSearch endpoint, returning the body.

    Signed with ``urllib`` + ``botocore`` rather than the ``opensearch-client`` layer,
    so this module stays dependency-free and usable from any domain regardless of
    which layers that domain happens to attach.
    """
    import json
    import urllib.request

    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session

    endpoint = os.environ.get(endpoint_env)
    if not endpoint:
        raise RuntimeError(f"{endpoint_env} is not set")
    if not endpoint.startswith("http"):
        endpoint = f"https://{endpoint}"
    url = f"{endpoint.rstrip('/')}/{path.lstrip('/')}"

    region = os.environ.get(region_env) or os.environ.get("AWS_REGION", "us-east-1")
    aws_request = AWSRequest(method="GET", url=url)
    credentials = Session().get_credentials().get_frozen_credentials()
    SigV4Auth(credentials, "es", region).add_auth(aws_request)

    # Fixed https OpenSearch endpoint from configuration, never caller input.
    request = urllib.request.Request(url, headers=dict(aws_request.headers), method="GET")
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
        return json.loads(response.read().decode() or "{}")


def opensearch_index_check(
    check_id: str = "opensearch",
    *,
    index_env: str,
    default_index: str | None = None,
    endpoint_env: str = "OPENSEARCH_ENDPOINT",
    region_env: str = "OPENSEARCH_REGION",
    timeout_seconds: float = DEFAULT_CHECK_TIMEOUT_SECONDS,
    critical: bool = True,
) -> DependencyCheck:
    """Probe the domain's own index with a signed ``GET /{index}/_search?size=0``.

    **This is the check a domain should use, not** :func:`opensearch_cluster_check`.
    A domain does not depend on the cluster's colour; it depends on its own index
    being readable by its own role. Those are different claims, and only the second
    one is this domain's business — the first belongs to the platform console, which
    holds cluster permissions for exactly that purpose.

    It is also the only version that works. Under fine-grained access control a
    domain's role carries index-level permissions, not ``cluster:monitor/health``, so
    the cluster probe returned ``403 Forbidden`` from every domain that used it — three
    domains reporting ``error`` on a healthy cluster, found by running the post-deploy
    smoke check against a real deployment. A health check that fails because it asked
    for a permission the service was never meant to hold is not evidence about the
    service.

    ``size=0`` returns hit counts and no documents, so no tenant data is read. The
    request maps to ``indices:data/read/search`` — precisely the permission the
    domain's real query path uses, which makes a pass meaningful: endpoint reachable,
    ENI attached, SigV4 accepted, FGAC role mapped, index or alias present, and the
    one permission that matters granted.

    ``default_index`` mirrors a caller that defaults its own index name in code (audit
    does this for its read alias) so the probe and the handler cannot disagree. Absent
    both the env var and a default, the check fails rather than skipping: a domain that
    does not know its index name is misconfigured.
    """

    def probe() -> None:
        from urllib.parse import quote

        index = os.environ.get(index_env) or default_index
        if not index:
            raise RuntimeError(f"{index_env} is not set")

        body = _opensearch_get(
            f"{quote(index, safe='*,-_.')}/_search?size=0",
            endpoint_env=endpoint_env,
            region_env=region_env,
            timeout_seconds=timeout_seconds,
        )
        if "hits" not in body:
            raise RuntimeError(f"search response for {index} carried no hits section")

    return DependencyCheck(
        id=check_id, probe=probe, timeout_seconds=timeout_seconds, critical=critical
    )


def opensearch_cluster_check(
    check_id: str = "opensearch",
    *,
    endpoint_env: str = "OPENSEARCH_ENDPOINT",
    region_env: str = "OPENSEARCH_REGION",
    timeout_seconds: float = DEFAULT_CHECK_TIMEOUT_SECONDS,
    critical: bool = True,
) -> DependencyCheck:
    """Probe OpenSearch with a SigV4-signed ``GET /_cluster/health``.

    **Only for a caller that legitimately holds cluster permissions** — in practice
    the platform console, which owns the cluster-wide view. A domain must use
    :func:`opensearch_index_check` instead: a domain role has index-level FGAC
    permissions and no ``cluster:monitor/health``, so this probe returns ``403`` and
    reports the domain as failing when nothing about the domain is wrong.

    A ``red`` cluster raises, so it lands in the ``error`` band. This is deliberately
    stricter than the platform console's normalisation, which maps ``red`` to
    ``degraded``: red means primary shards are unassigned, so reads against those
    shards fail outright, and calling that "degraded" under-reports it. ``yellow``
    passes here — replicas are unassigned but every read still succeeds — and the
    detailed colour is what the console surface is for.
    """

    def probe() -> None:
        body = _opensearch_get(
            "_cluster/health",
            endpoint_env=endpoint_env,
            region_env=region_env,
            timeout_seconds=timeout_seconds,
        )

        colour = str(body.get("status", "")).lower()
        if colour == "red":
            raise RuntimeError("cluster status is red — primary shards are unassigned")
        if not colour:
            raise RuntimeError("cluster health response carried no status")

    return DependencyCheck(
        id=check_id, probe=probe, timeout_seconds=timeout_seconds, critical=critical
    )
