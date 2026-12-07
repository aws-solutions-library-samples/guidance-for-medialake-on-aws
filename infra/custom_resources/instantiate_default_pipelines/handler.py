"""CloudFormation Custom Resource — deploy-time hydration through the signed seam.

Reconciles every entry in ``EntriesJson`` (default pipelines, the starter skill
pack) into the target tenant by calling the Templates Service's hydration entry
point — ``POST /templates/hydrate`` — over SigV4 through the shared API Gateway,
then polling each submitted job to settlement.

This replaces the previous direct-invoke path. The previous implementation invoked the
templates-api and pipelines-api Lambdas **directly**, wrapping each call in a
synthetic API Gateway event carrying fabricated authorizer claims
(``custom:permissions: "*:*"``) — a code path that could assert wildcard
permissions on behalf of nobody, bypassing the platform authorizer entirely.
Both synthetic-event builders and both fabricated claim sets are deleted; what
remains is an ordinary signed HTTP client:

* **Identity** is the ``pipeline-hydration`` service principal (SigV4 +
  ``X-Source-Service``), registered in the service registry with a two-entry
  ceiling: ``templates:admin`` (the hydrate route) and ``templates:read`` (the
  job poll). Nothing here can create a pipeline — the *import engine* does that,
  as the system installer actor the hydrate route resolves.
* **Reconciliation** (version drift, modified-since-import retention, the
  supersede) lives server-side in the hydrate route. This handler only reports.

Response hygiene, both halves found in production (see the progress doc):

* Failure reports are **bounded** — CloudFormation truncates a custom-resource
  response beyond 4096 bytes to ``Response object is too long.``, replacing the
  real failure with a message about the messenger.
* Delete/Update echo the **incoming** ``PhysicalResourceId`` when CloudFormation
  supplies one. Returning a constant on Delete after a failed Create (where the
  framework generated an id) is a PhysicalResourceId change during deletion,
  which CloudFormation rejects — landing the stack in ``ROLLBACK_FAILED``.

"""

import json
import logging
import os
import time
from urllib.parse import quote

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

_PHYSICAL_ID = "instantiate-default-pipelines"

#: Must match the service registry entry seeded by the API stack. The unsigned
#: header names the identity; the SigV4 signature over it is what the authorizer
#: verifies (the header is covered by SignedHeaders).
_SOURCE_SERVICE = "pipeline-hydration"

_SIGV4_SERVICE = "execute-api"
_REQUEST_TIMEOUT_SECONDS = 30

#: How long a single hydrated entry may take to be created and deployed. Each
#: pipeline entry is one resource (one create + one activate round trip); the
#: starter pack is two skills with no activation.
_JOB_POLL_TIMEOUT_SECONDS = 240
_JOB_POLL_INTERVAL_SECONDS = 5

_MAX_FAILURE_REPORT_BYTES = 3000

#: Where hydration publishes its own health. An EXPLICIT metric, not a metric
#: filter over the failure log: the log line is `_bounded_failure_report`'s
#: output, which has already been reshaped once, and a pattern filter stops
#: matching the day it is reworded — silently, while the alarm stays green.
#:
#: Emitted by BOTH callers of this module: the deploy-time custom resource and the
#: scheduled reconciliation sweep (``sweep.py``). Deliberately one metric for the
#: two, because the question the alarm answers is "is hydration healthy", and a
#: stack-failing custom resource is not detection — it tells whoever ran the
#: deploy, at deploy time, and says nothing about a seed that goes missing
#: afterwards.
METRIC_NAMESPACE = "MediaLake/Hydration"
FAILURES_METRIC = "HydrationFailures"
ENVIRONMENT_DIMENSION = "Environment"


def emit_failure_count(failures: int) -> None:
    """Publish this run's failure count. Zero is published too, deliberately.

    An alarm over a metric that only appears on failure cannot distinguish
    "healthy" from "nothing ran", so it has to treat missing data as one or the
    other and is wrong half the time. Publishing 0 on every successful run makes
    the metric continuous, so ``TreatMissingData.BREACHING`` on the alarm means
    what it says: no data is a hydration that stopped reporting.

    Never raises. A metric that cannot be published must not turn a successful
    hydration into a failed one — that would make the observability the outage.
    """
    environment = os.environ.get("ENVIRONMENT", "")
    if not environment:
        logger.warning("ENVIRONMENT is not set; skipping the hydration health metric")
        return
    try:
        client = botocore.session.Session().create_client(
            "cloudwatch", region_name=os.environ.get("AWS_REGION", "us-east-1")
        )
        client.put_metric_data(
            Namespace=METRIC_NAMESPACE,
            MetricData=[
                {
                    "MetricName": FAILURES_METRIC,
                    "Dimensions": [{"Name": ENVIRONMENT_DIMENSION, "Value": environment}],
                    "Value": float(failures),
                    "Unit": "Count",
                }
            ],
        )
    except Exception:  # noqa: BLE001 — see the docstring
        logger.warning("Could not publish the hydration health metric", exc_info=True)


#: Set once per invocation from the Lambda context so a failure report can name the
#: exact log STREAM, not just the log group. The CDK provider framework already
#: appends "Logs: /aws/lambda/<fn>" to a custom-resource failure, which tells you
#: which of the two hydration functions to open and nothing about WHERE in it — and
#: a hydration run emits a few hundred lines across every entry. The stream plus the
#: request id turns that into one filter expression.
_LOG_CONTEXT: dict[str, str] = {}


def _capture_log_context(context: object) -> None:
    """Record where this invocation is logging, for the failure report."""
    _LOG_CONTEXT.clear()
    for attr, key in (
        ("log_group_name", "logGroup"),
        ("log_stream_name", "logStream"),
        ("aws_request_id", "requestId"),
    ):
        value = getattr(context, attr, None)
        if isinstance(value, str) and value:
            _LOG_CONTEXT[key] = value


def _log_pointer() -> str:
    """A one-line "go here" for the CFN message, or ``""`` when unavailable.

    Deliberately part of the FAILURE MESSAGE and not just a log line: the message is
    the only thing that reaches `cdk deploy`'s output, and therefore the only thing a
    CodeBuild log or a terminal shows without anyone going to CloudWatch first. The
    console URL is included because reconstructing one by hand from a group and a
    stream requires URL-encoding both.
    """
    if not _LOG_CONTEXT:
        return ""
    group = _LOG_CONTEXT.get("logGroup", "")
    stream = _LOG_CONTEXT.get("logStream", "")
    request_id = _LOG_CONTEXT.get("requestId", "")
    parts = [f"logStream={stream}" if stream else "", f"requestId={request_id}"]
    pointer = " ".join(p for p in parts if p)
    if group and stream:
        region = os.environ.get("AWS_REGION", "us-east-1")
        encoded_group = quote(group, safe="")
        encoded_stream = quote(stream, safe="")
        pointer += (
            f" console=https://{region}.console.aws.amazon.com/cloudwatch/home"
            f"?region={region}#logsV2:log-groups/log-group/{encoded_group}"
            f"/log-events/{encoded_stream}"
        )
    return pointer


def _bounded_failure_report(summary: str, failures: list[str]) -> str:
    """Aggregate failures into a report that survives the CFN 4096-byte cap.

    Both trailers are measured BEFORE the body is clipped, and the budget reserves room
    for both. Reserving for only one of them was the first version of this: the clipped
    branch then appended a truncation notice the budget had not accounted for, and the
    result came out ~50 bytes over the stated bound. Under the CFN hard cap, so it broke
    nothing — which is exactly why it would have survived to the day someone lowered the
    bound to something that mattered.

    The log pointer is a reserved trailer rather than an append for a related reason: on
    a run with many failures — the case where truncation happens and a pointer is most
    needed — appending would push it past the cap and drop the part that says where to
    read the rest.
    """
    pointer = _log_pointer()
    suffix = f" — full detail: {pointer}" if pointer else ""
    notice = f" …[truncated; all {len(failures)} failures are in CloudWatch]"
    budget = _MAX_FAILURE_REPORT_BYTES - len((notice + suffix).encode("utf-8"))

    report = f"{len(failures)} {summary}: " + "; ".join(failures)
    if len(report.encode("utf-8")) <= _MAX_FAILURE_REPORT_BYTES - len(suffix.encode("utf-8")):
        return report + suffix
    clipped = report.encode("utf-8")[:budget].decode("utf-8", errors="ignore")
    return clipped + notice + suffix


def _signed_request(
    method: str, path: str, *, body: dict | None = None, tenant_id: str | None = None
) -> tuple[int, dict]:
    """One SigV4-signed HTTPS call through the shared gateway.

    Every call carries ``X-Tenant-ID``: the authorizer fails closed on a service
    call without it. The hydrate route still reads the TARGET tenant
    from its body — the header and the body name the same tenant, so the tenant
    stays a parameter of the call rather than an ambient default.
    """
    endpoint = os.environ.get("PLATFORM_API_BASE_URL", "").rstrip("/")
    if not endpoint:
        raise RuntimeError("PLATFORM_API_BASE_URL is not configured")
    url = f"{endpoint}{path}"
    payload = json.dumps(body) if body is not None else None

    headers = {"X-Source-Service": _SOURCE_SERVICE, "Content-Type": "application/json"}
    if tenant_id:
        headers["X-Tenant-ID"] = tenant_id

    session = botocore.session.Session()
    credentials = session.get_credentials()
    region = os.environ.get("AWS_REGION", "us-east-1")
    aws_request = AWSRequest(method=method, url=url, data=payload, headers=headers)
    # Signed AFTER every identity header is applied — a header outside
    # SignedHeaders is treated as absent by the authorizer.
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

    # Every exchange is logged, and a non-2xx is logged with its BODY. Without this the
    # only record of a rejected hydrate call was the caller's own summary string, so a
    # 4xx/5xx from the platform API arrived with the status and none of the reason the
    # API had actually sent — the response body is where a typed error code
    # (ENTITYVIEW-038, PIPE_003, TEMPLATE-017) and its message live.
    #
    # Bodies are truncated: a hydrate response can carry a whole resource document, and
    # a few hundred of those would be the log volume rather than the diagnosis.
    if 200 <= response.status_code < 300:
        logger.info("%s %s -> %s", method, path, response.status_code)
    else:
        logger.error(
            "%s %s -> %s; response body: %s",
            method,
            path,
            response.status_code,
            text[:1000] if text else "(empty)",
        )
    return response.status_code, parsed


#: How long to wait for an async teardown before retrying a collided re-import, and how
#: many times. 6 x 20s = 2 minutes, inside the CR's 10-minute budget with room for the
#: reconcile passes themselves. Measured on a dev environment: a pipeline teardown that had not
#: freed its name immediately had freed it comfortably within two minutes.
_TEARDOWN_WAIT_SECONDS = 20
_TEARDOWN_RETRIES = 6


def _hydrate_entry(entry: dict) -> str:
    """Reconcile one entry; return a short outcome string for the log.

    Raises on genuine failure. A ``retained_modified`` outcome is **not** a failure —
    the platform promised to retain a customised resource and did — but see
    :func:`_retained_summary` for why it is also not evidence of customisation.
    """
    tenant_id = entry["tenant_id"]
    status, body = _signed_request(
        "POST",
        "/templates/hydrate",
        body={
            "tenantId": tenant_id,
            "plane": entry["plane"],
            "entryId": entry["entry_id"],
            "version": entry["version"],
            "variables": entry.get("variables", {}),
        },
        # The route reads the TARGET tenant from the body; the header exists for
        # the authorizer, which fails closed on any service call without it.
        # The two name the same tenant, so nothing is ambient.
        tenant_id=tenant_id,
    )
    if status >= 300:
        raise RuntimeError(f"hydrate returned {status}: {json.dumps(body)[:300]}")

    data = body.get("data", body)
    action = data.get("action", "")
    if action == "noop":
        return "already at declared version"
    if action == "installed_newer":
        return f"a newer version ({data.get('installed_version')}) is installed; not downgraded"
    if action == "blocked":
        # Not a deploy failure: the tenant's shared resources cannot satisfy this entry's
        # ranges (or a hand-made resource holds an identity). The blockers say how to
        # clear it; failing every deploy until a tenant acts would block the platform.
        blockers = data.get("blockers") or []
        logger.warning(
            "Hydration blocked for %s: %s", entry["entry_id"], json.dumps(blockers)[:2000]
        )
        return f"blocked by {len(blockers)} shared-resource constraint(s); see log"
    if action == "retained_modified":
        return _retained_summary(data.get("supersede", {}).get("retained", []))

    job = data.get("job", {})
    job_id = job.get("jobId") or job.get("job_id")
    if not job_id:
        raise RuntimeError(f"hydrate returned no job id: {json.dumps(data)[:300]}")

    # A fresh import may hit a name collision from content that predates lineage — an
    # idempotent skip.
    #
    # After a supersede it is NEITHER a skip nor a genuine failure, which is what this
    # used to assume ("the old resource was just removed"). It was not removed:
    # `DELETE /pipelines/{id}` answers **202** with `status=DELETING` and async-invokes the
    # teardown, so the row — and its tenant-unique name — survives until SFN, Lambdas, IAM
    # and EventBridge rules are all destroyed. The re-import runs immediately and collides
    # with the corpse.
    #
    # Measured on a dev environment: eight of nine supersedes deleted the old pipeline and then
    # failed `PIPE_003 Pipeline name 'X' already exists`, leaving the tenant with EIGHT
    # FEWER default pipelines — no ingest for those media types — until a later run
    # recreated them. So the collision is reported here and retried by the caller once the
    # teardown has had time to finish, rather than failing the entry.
    allow_existing = action == "imported"
    return _await_job(tenant_id, entry["entry_id"], job_id, allow_existing=allow_existing)


#: How a destination reports that the name of a resource being torn down is still held.
#: Matched on the message as well as the code because only pipelines publishes a code for
#: it, and the same race exists wherever a destination deletes asynchronously.
_NAME_STILL_HELD = ("PIPE_003", "already exists")


def _is_name_still_held(error: str) -> bool:
    """Whether ``error`` is a superseded resource whose teardown has not finished.

    Distinguished from a genuine failure because the remedy differs entirely: waiting
    fixes this one and nothing else, and treating it as fatal is what left a tenant
    without its default pipelines.
    """
    return any(token in error for token in _NAME_STILL_HELD)


def _retained_summary(retained: list) -> str:
    """Describe a declined supersede without claiming the tenant caused it.

    This used to read ``retained (modified since import): <id>``, which asserts a tenant
    edit. It is not evidence of one, and for most of this feature's life it was usually
    wrong: the guard behind it compared the resource's current ``updatedAt`` against the
    timestamp recorded when the import *created* it, and an import that activates a
    resource — every hydrated pipeline, which is deployed as part of being hydrated —
    writes to it again after that timestamp is taken. A hydrated pipeline nobody had ever
    touched therefore read as modified from the moment it existed, and read that way
    forever.

    Measured on a dev environment: created ``22:51:20.900220Z``, lineage stamp ``22:51:21Z``, deploy
    write ``22:51:52.635044Z`` — a 31-second gap that is the import's own activation phase.
    All ten declined for this reason on a deploy where nothing had been edited.

    **The guard is now fixed at the source**: an import records the destination's own
    ``updatedAt`` as its baseline once it has finished writing, so the comparison is that
    service's clock against itself and an untouched default compares equal. Rows imported
    *before* that existed carry no baseline and still fall back to the creation clock, so
    they keep declining until they are superseded once by other means — which is why this
    wording is still needed rather than deleted.

    The wording therefore states what was observed (the resource has been written since
    its recorded import time) rather than who did it, and carries the reason code so the
    two cases the API distinguishes — ``modified_since_import`` and
    ``modification_unknown`` — stop being flattened into one sentence.
    """
    if not retained:
        return "retained: not superseded (no detail returned)"

    parts = []
    for row in retained:
        runtime_id = row.get("runtimeResourceId", row.get("runtime_resource_id", "?"))
        reason = row.get("reason", "unspecified")
        parts.append(f"{runtime_id} ({reason})")
    return (
        "retained: not superseded — written since its recorded import time: "
        + ", ".join(parts)
        + ". NOTE a resource imported before destination baselines were recorded compares "
        "against its creation time, and a hydrated pipeline is deployed as part of "
        "hydration, so for those rows this is the expected outcome for an untouched "
        "default and is NOT evidence of a tenant edit."
    )


def _await_job(tenant_id: str, entry_id: str, job_id: str, *, allow_existing: bool) -> str:
    """Poll an import job to settlement and return the created resource ids.

    Polls until **settled**, not merely terminal: a task already
    dispatched can land a resource-created write after the terminal transition,
    so stopping at terminal could report "nothing created" over a live pipeline.
    """
    deadline = time.time() + _JOB_POLL_TIMEOUT_SECONDS
    job: dict = {}
    while time.time() < deadline:
        status, body = _signed_request("GET", f"/templates/imports/{job_id}", tenant_id=tenant_id)
        if status >= 300:
            raise RuntimeError(f"could not read import job {job_id}: {status}")
        job = body.get("data", body)
        if job.get("settled") is True:
            break
        time.sleep(_JOB_POLL_INTERVAL_SECONDS)
    else:
        raise RuntimeError(
            f"import job {job_id} for {entry_id} did not settle within "
            f"{_JOB_POLL_TIMEOUT_SECONDS}s (state={job.get('state')})"
        )

    rows = job.get("resourceStates") or []
    if job.get("state") == "completed":
        # Shared installations: a completed job may have created nothing — it adopted
        # or upgraded resources other entries already installed — and that is success.
        return f"installed (job {job_id}, state completed)"
    created = [
        row
        for row in rows
        if str(row.get("createStatus") or row.get("status")) in ("created", "created_inactive")
    ]
    if created:
        ids = [str(row.get("runtimeResourceId") or "?") for row in created]
        return f"created {', '.join(ids)} (job {job_id}, state {job.get('state')})"

    # The job document is the evidence, and it used to be discarded here: the caller got
    # a one-line summary built from `resourceStates`, and the rest of the job — the
    # state, the per-row error codes, whatever the engine recorded on the levels — was
    # never written down anywhere. When the summary itself came out empty
    # ("person-entity-view: no detail") there was nothing left to consult.
    #
    # Logged whole, at ERROR, before the raise. Bounded because a job carries a row per
    # resource and a package can hold 100 of them.
    logger.error(
        "Import job %s for %s created nothing (state=%s, settled=%s). Full job document: %s",
        job_id,
        entry_id,
        job.get("state"),
        job.get("settled"),
        json.dumps(job, default=str)[:4000],
    )

    reasons = "; ".join(_row_reason(row) for row in rows)
    if allow_existing and ("PIPE_003" in reasons or "already exists" in reasons):
        return f"already instantiated (name collision, job {job_id})"
    raise RuntimeError(
        f"import job {job_id} for {entry_id} created nothing (state={job.get('state')}): {reasons}"
    )


def _row_reason(row: dict) -> str:
    """Render one unsatisfied resource-state row as a diagnosable reason.

    This used to be ``f"{logical_id}: {errorMessage or 'no detail'}"``, and on a test deployment
    both hydrated entity views reported exactly ``person-entity-view: no detail`` —
    which named the resource and then said nothing about it. Two independent things
    were lost:

    * ``createStatus``. A row still at ``pending`` did not fail a create; it never
      settled one, which means the state machine's transient retrier exhausted its
      budget (the import task's retryable branch raises and the machine's catch is a
      bare ``Pass``). That is a completely different diagnosis from ``failed``, and it
      is the one word that distinguishes them.
    * ``errorCode``. ``http_503`` versus ``ENTITYVIEW-002`` versus ``TEMPLATE-017``
      separates "the destination could not answer yet" from "the destination refused
      this content" without opening a log.

    So all three are always emitted, and the message is the only optional part. The
    status is included even when a message is present: a row can carry a message from
    a transient attempt and still be ``pending``, and that pairing IS the finding.
    """
    logical_id = row.get("resourceLogicalId") or row.get("resource_logical_id") or "?"
    status = row.get("createStatus") or row.get("status") or "no status"
    code = row.get("errorCode") or row.get("error_code")
    message = row.get("errorMessage") or row.get("error_message")

    detail = f"[{status}]"
    if code:
        detail += f" {code}"
    if message:
        detail += f" {message}"
    else:
        detail += " (no message recorded on the row — see the import-task logs)"
    return f"{logical_id}: {detail}"


def handler(event: dict, context: object) -> dict:
    """CDK Provider framework entry point."""
    _capture_log_context(context)
    request_type = event.get("RequestType", "")
    # Echo the id CloudFormation already holds (Update/Delete carry it). A Delete
    # that answers with a different id than the failed Create's framework-generated
    # one is rejected as an id change during deletion → ROLLBACK_FAILED.
    physical_id = event.get("PhysicalResourceId") or _PHYSICAL_ID

    logger.info(
        "RequestType=%s PhysicalResourceId=%s %s",
        request_type,
        physical_id,
        _log_pointer() or "(no log context on the invocation)",
    )

    if request_type == "Delete":
        # No-op — DeprovisionStack sweeper handles pipeline teardown on destroy.
        logger.info("Delete request — retaining hydrated resources; no action taken.")
        return {"PhysicalResourceId": physical_id}

    if request_type not in ("Create", "Update"):
        logger.warning("Unknown RequestType=%s — ignoring.", request_type)
        return {"PhysicalResourceId": physical_id}

    props = event.get("ResourceProperties", {})
    entries: list[dict] = json.loads(props.get("EntriesJson", "[]"))
    if not entries:
        raise RuntimeError(
            "EntriesJson property is empty — the hydration stack must pass the entry list."
        )

    failures, pending_teardown = _reconcile(entries)

    # Everything that collided with a resource still being torn down is retried, together,
    # after one wait. Together and not per-entry: the deletes were all issued in the first
    # pass and tear down in parallel, so one wait covers every one of them — sleeping per
    # entry would multiply the same wait by the number of entries and blow the Lambda's
    # budget on an operation that needs a single pause.
    for attempt in range(1, _TEARDOWN_RETRIES + 1):
        if not pending_teardown:
            break
        logger.info(
            "Waiting %ss for %d superseded resource(s) to finish tearing down (attempt %d/%d)",
            _TEARDOWN_WAIT_SECONDS,
            len(pending_teardown),
            attempt,
            _TEARDOWN_RETRIES,
        )
        time.sleep(_TEARDOWN_WAIT_SECONDS)
        retry_failures, pending_teardown = _reconcile(pending_teardown)
        failures.extend(retry_failures)

    # Anything still colliding after the last wait IS a failure — the tenant is missing a
    # resource the deployment promised, and a silent success here is how that goes
    # unnoticed until somebody uploads a file of that type.
    for entry in pending_teardown:
        ident = _ident(entry)
        failures.append(
            f"{ident}: the superseded resource still holds its name after "
            f"{_TEARDOWN_RETRIES * _TEARDOWN_WAIT_SECONDS}s of teardown; the tenant is "
            "missing this resource until the next deploy recreates it"
        )

    # Published BEFORE the raise: a stack-failing custom resource is not
    # detection, so the alarm needs the count whether or not this call goes on to
    # fail the deploy.
    emit_failure_count(len(failures))

    if failures:
        # Logged in full, one line per failure, BEFORE the bounded report is built. The
        # report is capped at 3000 bytes because CloudFormation replaces an oversized
        # custom-resource response with "Response object is too long." — so on a run with
        # many failures the message that reaches `cdk deploy` is a prefix, and this is
        # the only place the rest of them exist.
        logger.error("%d of %d hydration entr(ies) failed:", len(failures), len(entries))
        for index, failure in enumerate(failures, start=1):
            logger.error("  failure %d/%d: %s", index, len(failures), failure)
        raise RuntimeError(_bounded_failure_report("entr(ies) failed to hydrate", failures))

    logger.info("All %d hydration entr(ies) reconciled successfully.", len(entries))
    return {"PhysicalResourceId": physical_id}


def _ident(entry: dict) -> str:
    return f"{entry.get('entry_id')}@{entry.get('version')}→{entry.get('tenant_id')}"


def _reconcile(entries: list[dict]) -> tuple[list[str], list[dict]]:
    """Hydrate each entry once. Returns (hard failures, entries awaiting a teardown)."""
    failures: list[str] = []
    awaiting: list[dict] = []
    for entry in entries:
        ident = _ident(entry)
        try:
            outcome = _hydrate_entry(entry)
            logger.info("Hydrate %s: %s", ident, outcome)
        except Exception as exc:  # noqa: BLE001
            message = str(exc)
            if _is_name_still_held(message):
                logger.info(
                    "Hydrate %s: the superseded resource is still tearing down; will retry",
                    ident,
                )
                awaiting.append(entry)
                continue
            logger.error("Hydrate %s FAILED: %s", ident, exc, exc_info=True)
            failures.append(f"{ident}: {exc}")
    return failures, awaiting
