"""CloudFormation Custom Resource — seed every active tenant's default face index.

Runs on Create and Update of the Entity Service stack. It is a
**driver, not an implementation**: the provisioning sequence lives in the entities
domain's ``provision_face_index`` worker, and this handler cannot import it — custom
resources under ``infra/custom_resources/`` are bundled standalone, without the
entities domain layer. So it:

1. Lists tenants through the platform API — ``GET /tenants?status=active`` over SigV4
   as the registered ``entities-seed`` service principal (ceiling
   ``platform.tenants:read``). Never the tenants table: cross-domain reads are
   EventBridge-or-API only, and ``get_tenant_display.py`` documents why nobody may
   read that table directly.
2. Invokes the worker synchronously with the lifecycle batch (bootstrapping the
   entities service's ``TENANTLIFECYCLE#`` projection, which the sweep enumerates).
3. Invokes the worker synchronously once per active tenant with
   ``{"tenantId", "seed": true}`` and collects failures.

A failure fails the deploy — a tenant left without an index is an incomplete
deployment, and silent success here is how that goes unnoticed until the first face
attachment falls back to lazy provisioning and somebody wonders why the seed exists.

Delete is a no-op: DeprovisionStack's sweeper owns teardown through the runtime
resource registry the worker writes to.

Response hygiene follows ``instantiate_default_pipelines``: bounded failure reports
(CloudFormation truncates past 4096 bytes and replaces the real message) and the
incoming ``PhysicalResourceId`` echoed on Update/Delete.

"""

from __future__ import annotations

import json
import logging
import os

import boto3
import botocore.session
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.httpsession import URLLib3Session
from caller_proof import add_caller_proof

# Byte-identical copy of shared_utilities/identity_proof.py (this custom resource
# ships without the shared layer); test_identity_proof_parity pins the copies.
from identity_proof import IDENTITY_PROOF_HEADER, audience_for_url, mint_identity_proof

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

_PHYSICAL_ID = "seed-face-indexes"

#: Must match the service registry entry seeded by the API stack.
_SOURCE_SERVICE = "entities-seed"
_SIGV4_SERVICE = "execute-api"
_REQUEST_TIMEOUT_SECONDS = 30
_MAX_FAILURE_REPORT_BYTES = 3000

#: ``GET /tenants`` is unpaginated (``has_more`` is always false); this is a sanity
#: ceiling so a runaway response cannot turn into thousands of synchronous invokes.
_MAX_TENANTS_PER_SEED = 500


def _signed_get(path: str) -> tuple[int, dict]:
    endpoint = os.environ.get("PLATFORM_API_BASE_URL", "").rstrip("/")
    if not endpoint:
        raise RuntimeError("PLATFORM_API_BASE_URL is not configured")
    url = f"{endpoint}{path}"
    # The authorizer fails closed on a service call without X-Tenant-ID. The tenants
    # list is platform-scoped, so the default tenant is the honest value here.
    headers = {
        "X-Source-Service": _SOURCE_SERVICE,
        "X-Tenant-ID": os.environ.get("DEFAULT_TENANT_ID", "default"),
        "Accept": "application/json",
    }
    session = botocore.session.Session()
    credentials = session.get_credentials()
    region = os.environ.get("AWS_REGION", "us-east-1")
    aws_request = AWSRequest(method="GET", url=url, headers=headers)
    # The verifiable caller identity (a presigned sts:GetCallerIdentity) the custom
    # authorizer redeems at STS: API Gateway does not verify SigV4 on the
    # custom-authorized API. Added before signing, so it is signed too.
    aws_request.headers[IDENTITY_PROOF_HEADER] = mint_identity_proof(
        audience=audience_for_url(url),
        credentials=credentials.get_frozen_credentials(),
        region=region,
    )
    # Inside the signature: the authorizer binds this service to its role
    # (service-caller-proof design, section 9).
    add_caller_proof(aws_request, credentials)
    SigV4Auth(credentials, _SIGV4_SERVICE, region).add_auth(aws_request)
    response = URLLib3Session(timeout=_REQUEST_TIMEOUT_SECONDS).send(aws_request.prepare())
    text = response.content.decode("utf-8", errors="replace") if response.content else ""
    try:
        parsed = json.loads(text) if text else {}
    except ValueError:
        parsed = {"message": text[:300]}
    if not 200 <= response.status_code < 300:
        logger.error("GET %s -> %s; body: %s", path, response.status_code, text[:1000])
    return response.status_code, parsed


def _list_active_tenants() -> list[dict]:
    status, body = _signed_get("/tenants?status=active")
    if status >= 300:
        raise RuntimeError(f"GET /tenants returned {status}: {json.dumps(body)[:300]}")
    items = body.get("data") or []
    if isinstance(items, dict):
        items = items.get("items") or []
    tenants = [
        {
            "tenantId": str(t.get("tenantId") or t.get("tenant_id") or ""),
            "status": str(t.get("status") or "active"),
        }
        for t in items
    ]
    tenants = [t for t in tenants if t["tenantId"]]
    if len(tenants) > _MAX_TENANTS_PER_SEED:
        raise RuntimeError(
            f"GET /tenants returned {len(tenants)} tenants, over the seed's ceiling of "
            f"{_MAX_TENANTS_PER_SEED}; the list is unpaginated and this looks wrong"
        )
    logger.info("GET /tenants?status=active returned %d tenant(s)", len(tenants))
    return tenants


def _invoke_worker(function_name: str, payload: dict) -> dict:
    client = boto3.client("lambda")
    response = client.invoke(
        FunctionName=function_name,
        InvocationType="RequestResponse",
        Payload=json.dumps(payload).encode("utf-8"),
    )
    raw = response.get("Payload").read() if response.get("Payload") else b""
    if response.get("FunctionError"):
        raise RuntimeError(
            f"worker returned FunctionError={response['FunctionError']}: "
            f"{raw.decode('utf-8', errors='replace')[:500]}"
        )
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {"raw": raw.decode("utf-8", errors="replace")[:300]}


def _bounded_failure_report(failures: list[str]) -> str:
    notice = f" …[truncated; all {len(failures)} failures are in CloudWatch]"
    report = f"{len(failures)} tenant(s) could not be seeded: " + "; ".join(failures)
    if len(report.encode("utf-8")) <= _MAX_FAILURE_REPORT_BYTES:
        return report
    budget = _MAX_FAILURE_REPORT_BYTES - len(notice.encode("utf-8"))
    return report.encode("utf-8")[:budget].decode("utf-8", errors="ignore") + notice


def handler(event: dict, context: object) -> dict:  # noqa: ARG001
    """CDK Provider framework entry point."""
    request_type = event.get("RequestType", "")
    physical_id = event.get("PhysicalResourceId") or _PHYSICAL_ID
    logger.info("RequestType=%s PhysicalResourceId=%s", request_type, physical_id)

    if request_type == "Delete":
        logger.info("Delete request — face indexes are torn down by DeprovisionStack; no action.")
        return {"PhysicalResourceId": physical_id}
    if request_type not in ("Create", "Update"):
        logger.warning("Unknown RequestType=%s — ignoring.", request_type)
        return {"PhysicalResourceId": physical_id}

    props = event.get("ResourceProperties", {})
    worker = str(props.get("WorkerFunctionName") or "")
    if not worker:
        raise RuntimeError("WorkerFunctionName property is required")

    tenants = _list_active_tenants()

    # Projection first, so even a tenant whose seed fails below is known to the sweep.
    _invoke_worker(worker, {"lifecycle": tenants})

    failures: list[str] = []
    seeded = 0
    for tenant in tenants:
        tenant_id = tenant["tenantId"]
        try:
            result = _invoke_worker(worker, {"tenantId": tenant_id, "seed": True})
            logger.info("seed %s -> %s", tenant_id, json.dumps(result)[:300])
            seeded += 1
        except Exception as exc:  # noqa: BLE001 — collected, reported, then raised
            logger.exception("seed failed for tenant %s", tenant_id)
            failures.append(f"{tenant_id}: {exc}"[:300])

    if failures:
        raise RuntimeError(_bounded_failure_report(failures))

    return {
        "PhysicalResourceId": physical_id,
        "Data": {"TenantsSeeded": str(seeded)},
    }
