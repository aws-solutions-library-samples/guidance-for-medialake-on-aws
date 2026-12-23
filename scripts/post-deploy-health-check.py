#!/usr/bin/env python3
"""Post-deploy smoke check: self-test every domain, and fail the deploy on an error.

**The failure this catches.** A deploy can succeed in CloudFormation and still leave
a domain unable to serve a single request: a layer ARN that no longer resolves, a
module that did not make it into the package, a handler path that does not match, an
ENI that cannot attach, a table name environment variable that was renamed on one
side only. None of those produce a CloudFormation error, and none of them produce a
CloudWatch metric either — a Lambda that is never invoked reports zero invocations and
zero errors, which is indistinguishable from a healthy one. The first sign is a user
request failing, at some arbitrary later time.

So this runs the one thing that does detect it: each domain's own
``GET /{domain}/health``, executed inside that domain's function, which proves the
route resolved, the authorizer accepted the credential, every import resolved, the
runtime initialised including module-level environment reads, and the function
returned inside its timeout. Then it fails loudly, at deploy time, while the change
that caused it is still the obvious suspect.

**Why it calls the selftest endpoint rather than each domain directly.** The
observability Lambda already holds the seeded ``platform-observability`` service
identity and signs the inner call itself, and its IAM grant is scoped to ``*/health``
so it cannot be turned into a general proxy. Calling each domain from here would mean
this script needed that same scoped authority, and the fan-out logic would exist
twice.

**Why ``unknown`` does not fail.** A domain that declares no dependency checks, or
whose probe timed out, has told us nothing — and "nothing" is not evidence of a broken
deploy. Failing on it would make this script noisy enough to be routinely skipped,
which is the state every ignored check starts from. ``--strict`` is available for a
pipeline that wants the stronger contract; the exit code distinguishes the two cases.

Usage:
    scripts/post-deploy-health-check.py --profile <profile> --environment dev
    scripts/post-deploy-health-check.py --api-url https://... --strict
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any

try:
    import boto3
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
except ImportError:  # pragma: no cover - the deploy environment always has botocore
    print("boto3/botocore are required (pip install boto3)", file=sys.stderr)
    raise

_REPO = pathlib.Path(__file__).resolve().parents[1]


def _identity_proof_module() -> Any:
    """The shared identity-proof minter, loaded by path.

    Loaded from its file rather than imported as ``shared_utilities.identity_proof``,
    because the package ``__init__`` pulls in the Lambda runtime's dependencies.
    """
    import importlib.util

    path = _REPO / "layers/shared-utilities/python/shared_utilities/identity_proof.py"
    spec = importlib.util.spec_from_file_location("_ml_identity_proof", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _caller_proof_module() -> Any:
    """The shared caller-proof minter, loaded by path (see ``_identity_proof_module``)."""
    import importlib.util

    path = _REPO / "layers/shared-utilities/python/shared_utilities/caller_proof.py"
    spec = importlib.util.spec_from_file_location("_ml_caller_proof", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


#: Sent so the edge authorizer's IAM strategy resolves the seeded service identity
#: that carries ``platform.observability:read``. Without it a SigV4 caller resolves
#: to a service with no capabilities and every route denies, fail-closed.
SOURCE_SERVICE = "platform-observability"

#: ``X-Tenant-ID`` for this script's own calls. Every service-to-service call must
#: supply one (``IAMStrategy._resolve_service_tenant`` fails closed otherwise), and
#: it must not be a reserved id (``system``, ``platform``) or an empty-looking
#: deploy-time run has nothing real to attribute the call to. Overridable with
#: ``--tenant-id`` for a deployment with a specific test tenant; the capability
#: check is against the service's ``allowedActions``, not this value, so any
#: syntactically valid, non-reserved id is accepted.
DEFAULT_TENANT_ID = "deploy-health-check"

#: Bands that fail the deploy. ``unknown`` is deliberately absent — see the module
#: docstring — unless ``--strict`` is passed.
FAILING_BANDS = frozenset({"error"})
STRICT_FAILING_BANDS = frozenset({"error", "degraded", "unknown"})

#: One self-test can take up to the API's own budget; the domain's per-check timeout
#: is 3s and a handful run sequentially.
REQUEST_TIMEOUT_SECONDS = 40

#: Domains are probed in parallel because a serial sweep over 23 domains at a few
#: seconds each would push a deploy past the point where anyone waits for it.
MAX_CONCURRENCY = 6


def _ssm_value(session: Any, name: str, region: str | None = None) -> str | None:
    try:
        return session.client("ssm", region_name=region).get_parameter(Name=name)["Parameter"][
            "Value"
        ]
    except Exception:  # noqa: BLE001 - absence is a normal answer here
        return None


#: Where the REST API base URL lives, written by ``ApiStack``. The canonical
#: definition is ``SSMPaths.api_gateway_rest_api_endpoint`` in
#: ``infra/constants/_auth.py``; it is duplicated as a literal here because this script
#: runs standalone against a deployed account and must not import the CDK app.
#:
#: The first version of this lookup tried three *guessed* paths and none of them
#: existed, so the script could not resolve any real deployment: every invocation
#: stopped at "could not resolve the API URL" without checking a single domain. It
#: exited non-zero, so it was not silently green — but it had also never once actually
#: run, which was only discovered by pointing it at a live deploy. A test now asserts
#: this literal against the constants module, so the two cannot drift again.
API_ENDPOINT_SSM_PATH = "/{resource_prefix}/{environment}/api-gateway/rest-api-endpoint"

#: A fallback for a deployment whose endpoint parameter is missing but whose API id is
#: present. The id parameter is written by the same construct, so this is cheap
#: insurance rather than a second source of truth.
API_ID_SSM_PATH = "/{resource_prefix}/{environment}/api-gateway/rest-api-id"

#: The stage every route is served from, needed only for the id-based fallback.
API_STAGE = "v1"


def resolve_api_url(
    session: Any, resource_prefix: str, environment: str, region: str
) -> str | None:
    """Find the deployment's REST API base URL in SSM.

    ``region`` is passed to every SSM client explicitly rather than left to the
    session's default: ``boto3.Session(profile_name=...)`` does not always resolve a
    region (a temporary-credential profile commonly carries none), and an unresolved region
    makes ``session.client("ssm")`` raise before this function's own ``try/except``
    in ``_ssm_value`` ever runs — which looked identical to "the parameter does not
    exist" and sent every invocation to the same wrong conclusion as the three
    guessed paths this function's docstring already describes fixing once.
    """
    endpoint = _ssm_value(
        session,
        API_ENDPOINT_SSM_PATH.format(resource_prefix=resource_prefix, environment=environment),
        region,
    )
    if endpoint:
        return endpoint.rstrip("/")

    api_id = _ssm_value(
        session,
        API_ID_SSM_PATH.format(resource_prefix=resource_prefix, environment=environment),
        region,
    )
    if api_id:
        return f"https://{api_id}.execute-api.{region}.amazonaws.com/{API_STAGE}"
    return None


def signed_post(session: Any, url: str, region: str, tenant_id: str) -> tuple[int, dict[str, Any]]:
    """POST ``url`` with SigV4, returning ``(status, body)``.

    A non-2xx is returned rather than raised: an HTTP status is part of the result
    this script reports on, and turning it into an exception would lose the body that
    explains it.
    """
    request = AWSRequest(method="POST", url=url, data=b"{}")
    request.headers["Content-Type"] = "application/json"
    request.headers["X-Source-Service"] = SOURCE_SERVICE
    # Required on every service-to-service call: the authorizer's IAM strategy
    # fails closed on an absent X-Tenant-ID (see DEFAULT_TENANT_ID). Added before
    # signing, like the other headers, so it is covered by SignedHeaders.
    request.headers["X-Tenant-ID"] = tenant_id
    credentials = session.get_credentials().get_frozen_credentials()
    # The signed identity the authorizer verifies at STS (see check_session); added
    # before signing, so it is inside SignedHeaders too.
    proof = _identity_proof_module()
    request.headers[proof.IDENTITY_PROOF_HEADER] = proof.mint_identity_proof(
        audience=proof.audience_for_url(url), credentials=credentials, region=region
    )
    # The caller proof the authorizer requires of every service by default
    # (``api.caller_proof_required``); added before signing, so it is signed too.
    _caller_proof_module().add_caller_proof(request, credentials)
    SigV4Auth(credentials, "execute-api", region).add_auth(request)

    http_request = urllib.request.Request(  # noqa: S310 - fixed https API Gateway origin
        url, data=b"{}", headers=dict(request.headers), method="POST"
    )
    try:
        with urllib.request.urlopen(http_request, timeout=REQUEST_TIMEOUT_SECONDS) as response:  # noqa: S310
            return response.status, json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        body: dict[str, Any] = {}
        try:
            body = json.loads(exc.read().decode() or "{}")
        except (ValueError, OSError):
            body = {}
        return exc.code, body
    except (urllib.error.URLError, TimeoutError) as exc:
        return 0, {"error": str(exc)}


def check_session(session: Any, resource_prefix: str, environment: str, region: str) -> Any:
    """The session the self-tests are signed with: the deployment's check role.

    The authorizer binds a service caller by its VERIFIED role's tags, so the
    operator's own credentials (an SSO or admin role) act as nothing. The
    deployment provides ``{prefix}-{env}-post-deploy-check``, tagged
    ``platform-observability``; assume it. Falls back to the operator's session
    only when the role cannot be assumed, and says why. The authorizer always
    enforces the signed identity, so the operator's calls are then refused and the
    self-tests report that, rather than passing on a header alone.
    """
    account = session.client("sts", region_name=region).get_caller_identity()["Account"]
    role_arn = f"arn:aws:iam::{account}:role/{resource_prefix}-{environment}-post-deploy-check"
    try:
        creds = session.client("sts", region_name=region).assume_role(
            RoleArn=role_arn, RoleSessionName="post-deploy-health-check", DurationSeconds=900
        )["Credentials"]
    except Exception as exc:  # noqa: BLE001 — reported, then the operator session is used
        print(f"Could not assume {role_arn} ({exc}); signing as the operator", file=sys.stderr)
        return session
    return boto3.Session(
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
        region_name=region,
    )


def check_domain(
    session: Any, api_url: str, region: str, domain: str, tenant_id: str
) -> dict[str, Any]:
    """Self-test one domain, normalising every failure mode into a band."""
    status, body = signed_post(
        session,
        f"{api_url}/platform/observability/selftest/{domain}",
        region,
        tenant_id,
    )
    data = body.get("data") if isinstance(body, dict) else None

    if status == 0:
        return {
            "domain": domain,
            "band": "unknown",
            "reason": f"unreachable: {body.get('error')}",
        }
    if status >= 400 or not isinstance(data, dict):
        # An HTTP failure calling the self-test is a fault in THIS check, not
        # evidence about the domain, so it must not be reported as the domain's band.
        return {
            "domain": domain,
            "band": "unknown",
            "reason": f"HTTP {status} from the self-test",
        }

    return {
        "domain": domain,
        "band": str(data.get("band") or "unknown"),
        "reason": str(data.get("reason") or ""),
        "latencyMs": data.get("latencyMs"),
        "checks": data.get("checks") or [],
    }


def report(results: list[dict[str, Any]], failing: frozenset[str]) -> int:
    """Print one line per domain, worst first, and return the process exit code."""
    order = {"error": 0, "degraded": 1, "unknown": 2, "healthy": 3}
    results.sort(key=lambda r: (order.get(r["band"], 2), r["domain"]))

    for result in results:
        marks = " ".join(
            f"{check.get('id')}={check.get('band')}" for check in result.get("checks", [])
        )
        latency = f" {result['latencyMs']}ms" if result.get("latencyMs") is not None else ""
        detail = f"  {result['reason']}" if result.get("reason") else ""
        print(f"{result['band']:<9} {result['domain']:<14}{latency} {marks}{detail}")

    failures = [r for r in results if r["band"] in failing]
    print()
    if failures:
        print(
            f"FAILED — {len(failures)} of {len(results)} domain(s) reported "
            f"{'/'.join(sorted(failing))}: {', '.join(r['domain'] for r in failures)}",
            file=sys.stderr,
        )
        return 1
    print(f"OK — {len(results)} domain(s) self-tested, none reporting a failure band")
    return 0


def _deploy_config_path() -> pathlib.Path:
    """The deploy config the CDK app reads: ``$MEDIALAKE_DEPLOY_CONFIG`` or the default.

    scripts/resolve-deploy-config.py can write the effective file elsewhere and point
    the app at it with that variable; the check must read the same file.
    """
    override = os.environ.get("MEDIALAKE_DEPLOY_CONFIG")
    if override:
        return pathlib.Path(override)
    return pathlib.Path(__file__).resolve().parent.parent / "infra" / "deploy-config.yaml"


def _configured_prefix(default: str = "ml2") -> str:
    """The prefix this repo is actually configured to deploy, from `infra/deploy-config.yaml`.

    Hardcoding a default made this check fail on EVERY deploy of an environment whose prefix
    differs from it — "Could not resolve the API URL ... check that the deployment
    '<prefix>-dev' exists" while `<prefix>-<env>` sat there fully deployed. That fails `make deploy` after
    a successful 42-stack run, and a check that always fails is a check people stop reading.

    Parsed textually rather than with a YAML dependency: this script only needs one scalar,
    and it must not become unrunnable because a parser is missing.
    """
    config = _deploy_config_path()
    try:
        for line in config.read_text().splitlines():
            stripped = line.strip()
            if stripped.startswith("resource_prefix:"):
                value = stripped.split(":", 1)[1].strip().strip("\"'")
                if value:
                    return value
    except OSError:
        pass
    return default


def _configured_region(environment: str, config: pathlib.Path | None = None) -> str | None:
    """``environments.<environment>.aws_region`` from `infra/deploy-config.yaml`.

    Without it the check looked in the shell's region (the profile's, or
    ``AWS_DEFAULT_REGION``): a healthy us-east-1 deployment read from a us-west-2 shell
    failed with "Could not resolve the API URL". Parsed textually, like
    :func:`_configured_prefix`: the environment is a two-space-indented key under
    ``environments:`` and ``aws_region`` sits inside its block.
    """
    config = config or _deploy_config_path()
    try:
        lines = config.read_text().splitlines()
    except OSError:
        return None
    in_environments = in_target = False
    for line in lines:
        text = line.split("#", 1)[0].rstrip()
        if not text.strip():
            continue
        indent = len(text) - len(text.lstrip())
        if indent == 0:
            in_environments = text == "environments:"
            in_target = False
        elif in_environments and indent == 2:
            in_target = text.strip() == f"{environment}:"
        elif in_target and text.strip().startswith("aws_region:"):
            value = text.split(":", 1)[1].strip().strip("\"'")
            return value or None
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", help="AWS profile to sign with")
    parser.add_argument("--region", default=None)
    parser.add_argument("--environment", default="dev")
    parser.add_argument("--resource-prefix", default=_configured_prefix())
    parser.add_argument("--api-url", help="REST API base URL; resolved from SSM when omitted")
    parser.add_argument(
        "--domains",
        help="Comma-separated domains to check. Defaults to every domain in the layer list.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Also fail on degraded and unknown, not just error.",
    )
    parser.add_argument(
        "--tenant-id",
        default=DEFAULT_TENANT_ID,
        help=(
            "X-Tenant-ID for this script's own service calls (required by the "
            "authorizer; see DEFAULT_TENANT_ID). Must not be 'system' or 'platform'."
        ),
    )
    args = parser.parse_args()

    session = boto3.Session(profile_name=args.profile) if args.profile else boto3.Session()
    region = (
        args.region
        or os.environ.get("AWS_REGION")
        or _configured_region(args.environment)
        or session.region_name
        or "us-east-1"
    )
    signing_session = check_session(session, args.resource_prefix, args.environment, region)

    api_url = args.api_url or resolve_api_url(
        session, args.resource_prefix, args.environment, region
    )
    if not api_url:
        print(
            f"Could not resolve the API URL in {region}. Pass --api-url or --region, "
            f"or check that the deployment '{args.resource_prefix}-{args.environment}' "
            "exists there.",
            file=sys.stderr,
        )
        return 2

    domains = (
        [d.strip() for d in args.domains.split(",") if d.strip()]
        if args.domains
        else _default_domains()
    )
    if not domains:
        print("No domains to check.", file=sys.stderr)
        return 2

    print(f"Self-testing {len(domains)} domain(s) against {api_url}\n")
    with ThreadPoolExecutor(max_workers=min(MAX_CONCURRENCY, len(domains))) as pool:
        results = list(
            pool.map(
                lambda domain: check_domain(
                    signing_session, api_url, region, domain, args.tenant_id
                ),
                domains,
            )
        )

    return report(results, STRICT_FAILING_BANDS if args.strict else FAILING_BANDS)


def _default_domains() -> list[str]:
    """Every domain, read from the infra layer list rather than duplicated here.

    ``LambdaLayers.DOMAIN_LAYER_NAMES`` is the single source of truth for what a
    domain is; a copy in this script would drift and the symptom would be a newly
    added domain silently never being smoke-checked.
    """
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra"))
    try:
        from constants import LambdaLayers, PlatformObservability

        excluded = set(PlatformObservability.SELFTEST_EXCLUDED_DOMAINS)
        return [
            name.removeprefix("domain-")
            for name in LambdaLayers.DOMAIN_LAYER_NAMES
            if name.removeprefix("domain-") not in excluded
        ]
    except Exception as exc:  # noqa: BLE001
        print(
            f"Could not read the domain list from infra/constants: {exc}",
            file=sys.stderr,
        )
        return []


if __name__ == "__main__":
    sys.exit(main())
