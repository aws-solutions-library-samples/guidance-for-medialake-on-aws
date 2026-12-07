"""External Step Functions Step node handler.

1.1.0 — makes input staging survive a multi-GB source. Two changes, and the
first is the one that matters:

* the node now declares ``default_timeout_seconds: 300`` (was unset, so it
  inherited a 30 s Lambda). The staging copy runs SYNCHRONOUSLY in this submit
  invocation, before ``StartExecution``, so 30 s was a ceiling on how large an
  input could be staged at all. Measured on a real 4.37 GB ingest: two
  invocations died on ``Node approaching Lambda timeout`` and only the third
  succeeded, each failed attempt having re-copied the whole object.
* the copy itself uses parallel ``UploadPartCopy`` with 128 MiB parts for
  anything above 64 MiB, rather than a single ``CopyObject``. See
  ``_server_side_copy`` — this corrects an earlier assumption of mine that a
  single server-side request would be faster, which measurement disproved.

No config or contract change.


Invokes a Step Functions state machine in the tenant's own AWS account
(not managed by Media Lake). Targets MUST be registered — an admin-gated
registry entry (Integration Service: account, state machine ARN, role)
created before any pipeline may reference it.

Free-form ARN entry in node config is PROHIBITED: pipeline-edit rights
must not equal cross-account data-egress rights.

Execution lifecycle (task_token pattern):

1. Resolve the registered target via the Integration Service registry
   (SigV4 GET /integrations/sfn-targets/{id} through ``ctx.http``) —
   the target must exist AND be ``active`` (fail-closed otherwise).
2. Assume the registered invocation role (STS) — credentials never touch
   pipeline state or logs.
3. ``StartExecution`` on the external machine with the rendered input.
4. Register the async job (``submit_async_job``) so the
   completion router resumes this exact step, and park on the task token.

Resume path: the external side (or an operator bridge) reports terminal
status through the ``media-lake.nodes`` completion source — e.g. the
``POST /pipelines/async-jobs/media-lake.nodes/{job_id}/complete`` webhook
— correlated on this node's ``execution_name``. The router validates the
result at the boundary before it enters the node output contract (see
``async_job_router/boundary.py``): the external output must be a JSON
object within the size cap; unexpected top-level envelope keys are
stripped and flagged. Oversize/unparseable results are classified
``NodeContractError`` and the raw result never propagates downstream.
Timeouts are swept by the stale sweeper (``NodeTimeoutError`` semantics).

"""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
except ImportError:
    from medialake_node_core.context import NodeContext, NodeInput, NodeOutput
    from node_middleware.decorator import node_handler

from medialake_node_core.async_jobs import DuplicateAsyncJobError, submit_async_job
from medialake_node_core.errors import (
    NodePermanentError,
    NodeThrottledError,
    NodeTransientError,
)
from medialake_node_core.node_variable_resolver import with_trigger_spelling_aliases


def _get_sts_client():
    """Lazy STS client (side-effect-free import)."""
    import boto3

    return boto3.client("sts")


def _parse_s3_uri(s3_uri: str) -> tuple[str, str]:
    """Parse ``s3://bucket/key`` into ``(bucket, key)`` (raises on malformed)."""
    if not isinstance(s3_uri, str) or not s3_uri.startswith("s3://"):
        msg = f"external-sfn-step: not an s3:// URI: {s3_uri!r}"
        raise NodePermanentError(msg)
    path = s3_uri[len("s3://") :]
    if "/" not in path:
        msg = f"external-sfn-step: s3 URI has no key: {s3_uri!r}"
        raise NodePermanentError(msg)
    idx = path.index("/")
    bucket, key = path[:idx], path[idx + 1 :]
    if not bucket or not key:
        msg = f"external-sfn-step: empty bucket or key in {s3_uri!r}"
        raise NodePermanentError(msg)
    return bucket, key


def _get_by_pointer(obj: dict[str, Any], dotted: str) -> Any:
    """Read a value at a dot-path (e.g. ``input.s3uri``) from a nested dict."""
    cursor: Any = obj
    for part in dotted.split("."):
        if isinstance(cursor, dict) and part in cursor:
            cursor = cursor[part]
        else:
            return None
    return cursor


def _set_by_pointer(obj: dict[str, Any], dotted: str, value: Any) -> None:
    """Set a value at a dot-path, creating intermediate dicts as needed."""
    parts = dotted.split(".")
    cursor: Any = obj
    for part in parts[:-1]:
        nxt = cursor.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cursor[part] = nxt
        cursor = nxt
    cursor[parts[-1]] = value


def _find_first_s3_uri(value: Any) -> str | None:
    """Recursively return the first ``s3://`` string found in a nested object."""
    if isinstance(value, str):
        return value if value.startswith("s3://") else None
    if isinstance(value, dict):
        for v in value.values():
            found = _find_first_s3_uri(v)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find_first_s3_uri(item)
            if found:
                return found
    return None


def _resolve_asset_source_uri(ctx: NodeContext, asset_id: str) -> str | None:
    """Resolve an asset's raw source ``s3://`` URI via the Asset Service.

    Manual triggers (Asset Bin) carry only ``asset_id`` — not the source media
    URI — so a ``{{uri}}`` template cannot resolve. This fetches the asset tree
    (``GET /assets/{id}``, SigV4 as the ``pipeline-node`` service principal which
    holds ``assets:read``) and returns the raw ``s3://`` location of the SOURCE
    representation (preferring purposes ``source/original`` > ``master/preservation``
    > ``master/mezzanine``), falling back to the first ``s3://`` location anywhere in
    the tree. Returns
    ``None`` when no asset service is configured or no s3 location is found.
    """
    base_url = os.environ.get("ASSET_SERVICE_URL", "").rstrip("/")
    if not base_url or not asset_id:
        return None
    # The Asset Service mounts its routes under the ``/v1`` base path (same
    # convention AssetAccessor.find_representation / .resolve / .update_metadata
    # use). ASSET_SERVICE_URL is the bare API origin (no version segment), so
    # the ``/v1`` prefix must be added here — omitting it hits a non-existent
    # route and API Gateway answers 403, which the HttpClient does NOT raise on.
    url = f"{base_url}/v1/assets/{asset_id}"
    try:
        response = ctx.http.get(url)
    except Exception as exc:  # noqa: BLE001 — best-effort resolution
        ctx.logger.warning(
            "external-sfn-step: asset source resolution request failed",
            extra={"asset_id": asset_id, "error": str(exc)},
        )
        return None

    # HttpClient only raises on transport errors / exhausted 5xx retries; a 4xx
    # (e.g. 403/404) is returned as a normal response. Surface it explicitly so
    # a resolution miss is diagnosable rather than a silent ``None``.
    status = getattr(response, "status_code", None)
    if status is not None and status != 200:
        body = ""
        try:
            body = (response.text or "")[:300]
        except Exception:  # noqa: BLE001
            body = "<unreadable>"
        ctx.logger.warning(
            "external-sfn-step: asset source resolution returned non-200",
            extra={"asset_id": asset_id, "status_code": status, "body": body},
        )
        return None

    try:
        payload = response.json() if hasattr(response, "json") else json.loads(response.text)
    except Exception as exc:  # noqa: BLE001 — best-effort resolution
        ctx.logger.warning(
            "external-sfn-step: asset source response not JSON",
            extra={"asset_id": asset_id, "error": str(exc)},
        )
        return None

    data = payload.get("data", payload) if isinstance(payload, dict) else {}
    reps = data.get("representations", []) if isinstance(data, dict) else []

    def _rank(rep: dict[str, Any]) -> int:
        # Canonical ``type/subtype`` purposes, from the closed registry in
        # ``assets.domain.purposes``. This ranked the PRE-MIGRATION flat spellings
        # (``source_original`` / ``original`` / ``master``), which no representation
        # carries any more — so every candidate ranked 99, the sort below became a
        # no-op, and this staged whichever representation the Asset Service happened
        # to return first: a thumbnail or a viewing proxy just as readily as the
        # source bytes the external step was meant to receive. Silent, and wrong.
        purposes = [str(p).lower() for p in (rep.get("purposes") or [])]
        for i, wanted in enumerate(("source/original", "master/preservation", "master/mezzanine")):
            if wanted in purposes:
                return i
        return 99

    for rep in sorted((r for r in reps if isinstance(r, dict)), key=_rank):
        found = _find_first_s3_uri(rep)
        if found:
            return found
    return _find_first_s3_uri(data)


#: Below this, a single ``CopyObject`` is trivially fast and multipart's
#: orchestration would only add overhead. Above it, parallel part copies win.
_SINGLE_COPY_MAX_BYTES = 64 * 1024**2

#: Part size for the multipart path. The managed default is 8 MiB, which makes a
#: 4 GiB object ~560 ``UploadPartCopy`` round trips; at 128 MiB it is ~35, while
#: still leaving enough parts to saturate the concurrency below. Well under
#: UploadPartCopy's own 5 GiB-per-part ceiling.
_MULTIPART_CHUNK_BYTES = 128 * 1024**2

#: Parts copied concurrently. The copy is server-side S3→S3, so the cost is
#: request round trips rather than bandwidth, and raising this shortens the wall
#: clock almost linearly until the part count runs out.
_MULTIPART_CONCURRENCY = 20


def _server_side_copy(
    s3: Any, src_bucket: str, src_key: str, dest_bucket: str, dest_key: str
) -> None:
    """Copy an S3 object server-side, in parallel parts for anything sizeable.

    **A correction.** An earlier revision of this function replaced the managed
    transfer with a single ``CopyObject`` for everything under 5 GiB, on the
    assumption that one server-side request must beat many. Measured on a real
    4.37 GB ingest, it did not: the single ``CopyObject`` did not return inside
    the submit Lambda's ~23 s of usable budget, whereas the reporter's original
    measurement of the managed transfer was 14.5 s for 3.2 GB. ``CopyObject``
    blocks until S3 has copied every byte with no parallelism available, so its
    duration scales with object size and cannot be tuned. Parallel part copies
    were the better mechanism all along; the 8 MiB default part size, not
    multipart itself, was what made it slow.

    So: one ``CopyObject`` only for genuinely small objects, and above that
    ``UploadPartCopy`` in parallel with parts large enough to keep the request
    count low.

    This is an optimisation, NOT the fix. A synchronous multi-GB copy cannot be
    made to fit reliably in 30 s by any part size, which is why the node also
    declares its own ``default_timeout_seconds``; see the manifest. Without that
    the copy only completes because the deterministic destination key makes it
    idempotent and a retry eventually finds it done — at the cost of re-copying
    the whole object each attempt.
    """
    head = s3.head_object(Bucket=src_bucket, Key=src_key)
    size = int(head.get("ContentLength") or 0)

    if size <= _SINGLE_COPY_MAX_BYTES:
        s3.copy_object(
            CopySource={"Bucket": src_bucket, "Key": src_key},
            Bucket=dest_bucket,
            Key=dest_key,
        )
        return

    from boto3.s3.transfer import TransferConfig

    s3.copy(
        {"Bucket": src_bucket, "Key": src_key},
        dest_bucket,
        dest_key,
        Config=TransferConfig(
            multipart_threshold=_SINGLE_COPY_MAX_BYTES,
            multipart_chunksize=_MULTIPART_CHUNK_BYTES,
            max_concurrency=_MULTIPART_CONCURRENCY,
        ),
    )


def _stage_input_object(
    ctx: NodeContext,
    external_input: dict[str, Any],
    staging: dict[str, Any],
    source_data: dict[str, Any],
) -> None:
    """Copy a referenced input object into a target-readable bucket, in place.

    Many external targets run under their own IAM role and cannot read
    Media Lake's private source buckets. When ``input_staging`` is configured,
    the node server-side-copies the object referenced at ``source_pointer`` into
    ``destination_bucket`` (a bucket the registered target CAN read) using the
    node's OWN role — the target is never modified — and rewrites the pointer to
    the staged URI before StartExecution. Idempotent per (tenant, stage id,
    object) so a retry re-copies the same deterministic key.

    The copy is synchronous inside the submit Lambda, so its speed is a
    correctness concern, not just a performance one: see :func:`_server_side_copy`
    for why 1.1.0 replaced the managed-transfer default that timed the node out on
    multi-GB inputs.

    When ``source_pointer`` does not resolve to an ``s3://`` URI (e.g. a manual
    Asset Bin trigger provides only ``asset_id``, so a ``{{uri}}`` template is
    left literal), the node resolves the asset's raw source ``s3://`` URI from
    the Asset Service before staging.
    """
    import boto3
    from botocore.exceptions import ClientError

    source_pointer = str(staging.get("source_pointer") or "input.s3uri")
    dest_bucket = str(staging.get("destination_bucket") or "")
    dest_prefix = str(staging.get("destination_prefix") or "media-lake-staging").strip("/")
    if not dest_bucket:
        msg = "external-sfn-step: input_staging.destination_bucket is required when staging is enabled"
        raise NodePermanentError(msg)

    source_uri = _get_by_pointer(external_input, source_pointer)
    if not isinstance(source_uri, str) or not source_uri.startswith("s3://"):
        # Fall back to resolving the asset's raw source s3 URI from asset_id
        # (manual/Asset Bin triggers carry no source URI, only asset_id).
        asset_id = str(
            source_data.get("asset_id")
            or source_data.get("assetId")
            or external_input.get("uuid")
            or ""
        ).strip()
        resolved = _resolve_asset_source_uri(ctx, asset_id) if asset_id else None
        if resolved:
            source_uri = resolved
            _set_by_pointer(external_input, source_pointer, source_uri)
            ctx.logger.info(
                "external-sfn-step: resolved asset source URI for staging",
                extra={"asset_id": asset_id, "source_uri": source_uri},
            )
        else:
            msg = (
                f"external-sfn-step: input_staging.source_pointer {source_pointer!r} did not "
                f"resolve to an s3:// URI (got {_get_by_pointer(external_input, source_pointer)!r}) "
                f"and no asset source URI could be resolved (asset_id={asset_id!r})"
            )
            raise NodePermanentError(msg)

    src_bucket, src_key = _parse_s3_uri(source_uri)

    # Deterministic destination key: stable per (tenant, stage id, filename) so
    # an SQS/Lambda retry re-copies to the same key rather than orphaning objects.
    stage_id = str(external_input.get("uuid") or ctx.node_run_id or uuid.uuid4().hex)
    basename = src_key.rsplit("/", 1)[-1] or "object"
    dest_key = f"{dest_prefix}/{ctx.tenant_id}/{stage_id}/{basename}"
    dest_uri = f"s3://{dest_bucket}/{dest_key}"

    if src_bucket == dest_bucket and src_key == dest_key:
        return  # already staged

    s3 = boto3.client("s3")
    try:
        _server_side_copy(s3, src_bucket, src_key, dest_bucket, dest_key)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in ("SlowDown", "RequestTimeout", "ThrottlingException"):
            msg = f"external-sfn-step: input staging copy throttled ({code})"
            raise NodeThrottledError(msg) from exc
        msg = f"external-sfn-step: failed to stage input {source_uri} -> {dest_uri}: {code or exc}"
        raise NodePermanentError(msg) from exc

    _set_by_pointer(external_input, source_pointer, dest_uri)
    ctx.logger.info(
        "external-sfn-step: staged input object into target-readable bucket",
        extra={
            "source_uri": source_uri,
            "staged_uri": dest_uri,
            "source_pointer": source_pointer,
        },
    )


def _resolve_registered_target(ctx: NodeContext, target_id: str) -> dict[str, Any]:
    """Resolve the registered target from the Integration Service registry.

    Fail-closed: a missing, unreadable, or inactive target is a permanent
    error — the step never falls back to any ARN found in config.
    """
    base_url = os.environ.get("INTEGRATIONS_SERVICE_URL", "").rstrip("/")
    if not base_url:
        msg = "external-sfn-step: INTEGRATIONS_SERVICE_URL is not configured"
        raise NodePermanentError(msg)

    url = f"{base_url}/integrations/sfn-targets/{target_id}"
    try:
        response = ctx.http.get(url)
        payload = response.json() if hasattr(response, "json") else json.loads(response.text)
    except Exception as exc:
        msg = f"external-sfn-step: failed to resolve registered target {target_id}: {exc}"
        raise NodeTransientError(msg) from exc

    # Judge the STATUS before the body. `HttpClient._request` neither calls
    # `raise_for_status()` nor retries 4xx, so an error response arrives here as a
    # perfectly ordinary payload — and since an error body carries no
    # `state_machine_arn`, the check below used to report every one of them as
    # "not registered". A 403 from the custom authorizer (the service identity
    # missing `integrations:read`) therefore presented as a missing registration,
    # sending the reader to the registry while the truth sat in the authorizer log.
    status = getattr(response, "status_code", None)
    if status is None:
        status = getattr(response, "status", None)
    if isinstance(status, int) and not (200 <= status < 300):
        if status in (401, 403):
            msg = (
                f"external-sfn-step: not authorized to resolve target {target_id} "
                f"(HTTP {status}). The target may well be registered — this is the "
                "node's own service identity being denied. Check that "
                "SERVICE#pipeline-node carries `integrations:read`, and read the "
                "custom authorizer log rather than this one."
            )
            raise NodePermanentError(msg)
        if status == 404:
            msg = (
                f"external-sfn-step: target {target_id} is not registered (HTTP 404). "
                "Register it through the Integration Service; free-form ARN entry is "
                "prohibited."
            )
            raise NodePermanentError(msg)
        # 5xx and anything else unexpected: the Integration Service is reachable but
        # unhealthy, which is worth another attempt rather than a permanent failure.
        msg = (
            f"external-sfn-step: resolving target {target_id} returned HTTP {status} "
            "from the Integration Service"
        )
        raise NodeTransientError(msg)

    # json_response envelopes data; accept both {data: {...}} and flat shapes,
    # camelCase (API boundary) and snake_case.
    target = payload.get("data", payload) if isinstance(payload, dict) else {}
    if not isinstance(target, dict) or not (
        target.get("state_machine_arn") or target.get("stateMachineArn")
    ):
        msg = (
            f"external-sfn-step: target {target_id} resolved to a response carrying no "
            "state machine ARN. Targets must be registered via the Integration "
            "Service; free-form ARN entry is prohibited."
        )
        raise NodePermanentError(msg)

    status = str(target.get("status", ""))
    if status != "active":
        msg = f"external-sfn-step: target {target_id} is not active (status={status or 'unknown'})"
        raise NodePermanentError(msg)

    return {
        "target_id": target_id,
        "name": str(target.get("name", "")),
        "account_id": str(target.get("account_id") or target.get("accountId") or ""),
        "state_machine_arn": str(
            target.get("state_machine_arn") or target.get("stateMachineArn") or ""
        ),
        "role_arn": str(target.get("role_arn") or target.get("roleArn") or ""),
    }


def _start_external_execution(
    ctx: NodeContext,
    target: dict[str, Any],
    execution_name: str,
    external_input: dict[str, Any],
) -> str:
    """Assume the registered role and StartExecution on the external machine.

    Returns the external execution ARN. Credentials are held in-memory only —
    never logged, never persisted to pipeline state.
    """
    import boto3
    from botocore.exceptions import ClientError

    sts = _get_sts_client()
    try:
        assumed = sts.assume_role(
            RoleArn=target["role_arn"],
            RoleSessionName=f"ml-ext-sfn-{ctx.node_run_id[:16] or uuid.uuid4().hex[:16]}",
        )
    except ClientError as exc:
        msg = (
            f"external-sfn-step: cannot assume registered role for target "
            f"{target['target_id']}: {exc.response.get('Error', {}).get('Code', 'unknown')}"
        )
        raise NodePermanentError(msg) from exc

    creds = assumed["Credentials"]
    sfn = boto3.client(
        "stepfunctions",
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
    )

    try:
        resp = sfn.start_execution(
            stateMachineArn=target["state_machine_arn"],
            name=execution_name,
            input=json.dumps(external_input, default=str),
        )
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code == "ThrottlingException":
            msg = f"external-sfn-step: StartExecution throttled for target {target['target_id']}"
            raise NodeThrottledError(msg) from exc
        if code == "ExecutionAlreadyExists":
            # Idempotent retry — the execution already started on a previous
            # attempt; the pending-job registration below dedupes the park.
            return (
                f"{target['state_machine_arn'].replace(':stateMachine:', ':execution:')}"
                f":{execution_name}"
            )
        msg = f"external-sfn-step: StartExecution failed for target {target['target_id']}: {code}"
        raise NodePermanentError(msg) from exc

    return str(resp.get("executionArn", ""))


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Invoke an external state machine via a registered target and park.

    Config fields:
        target_registration_id: ID of the registered integration target.
        input_template: JSON template for the external machine's input.
        timeout_seconds: Maximum wait time (default 900s).
        validate_output: Whether to validate the result (default true;
            boundary validation is enforced by the completion router).
    """
    config = ctx.config
    target_id = config.get("target_registration_id")
    if not target_id:
        msg = (
            "external-sfn-step: 'target_registration_id' is required "
            "(targets must be registered via the Integration Service; "
            "free-form ARN entry is prohibited)"
        )
        raise NodePermanentError(msg)

    input_template = config.get("input_template", {})
    timeout_seconds = int(config.get("timeout_seconds", 900))
    validate_output = bool(config.get("validate_output", True))

    source_data = inputs.data or {}
    external_input = _render_input_template(input_template, source_data)

    # Deterministic per node run — an SQS/Lambda retry re-mints the same name,
    # so StartExecution dedupes on ExecutionAlreadyExists.
    execution_name = f"ext-{ctx.node_run_id[:24] or uuid.uuid4().hex[:24]}"

    # Correlation marker echoed back on the external execution's
    # "Step Functions Execution Status Change" event (in ``detail.input``).
    # The external state machine is not Media Lake-aware and never calls the
    # completion webhook, so the execution_event_processor bridges its terminal
    # event to the async-job router by reading this marker — mirroring how
    # mediaconvert-submit stamps tenant into ``userMetadata``. ``job_id`` MUST
    # equal ``execution_name`` (the async-job ``external_ref`` registered below)
    # so the router correlates on ``JOB#media-lake.nodes#{job_id}``. Namespaced
    # under a reserved key so it can never collide with the user's input_template;
    # the external machine simply ignores the extra field.
    if isinstance(external_input, dict):
        external_input["_medialake_external_ref"] = {
            "tenant_id": ctx.tenant_id,
            "job_id": execution_name,
            "event_source": "media-lake.nodes",
        }

    # 0. Optionally stage a referenced input object into a bucket the external
    # target can read (external targets run under their own role and often cannot
    # read Media Lake's private buckets). Uses the node's own role; the target
    # is never modified. No-op unless ``input_staging`` is configured.
    staging = config.get("input_staging")
    if isinstance(staging, dict) and staging.get("destination_bucket"):
        if isinstance(external_input, dict):
            _stage_input_object(ctx, external_input, staging, source_data)
        else:
            msg = "external-sfn-step: input_staging requires a dict input_template"
            raise NodePermanentError(msg)

    # 1. Resolve the registered target (fail-closed).
    target = _resolve_registered_target(ctx, str(target_id))

    ctx.logger.info(
        "external-sfn-step: submitting external execution",
        extra={
            "target_registration_id": target_id,
            "target_name": target["name"],
            "execution_name": execution_name,
            "timeout_seconds": timeout_seconds,
            "validate_output": validate_output,
        },
    )

    # 2+3. Assume the registered role, start the external machine.
    external_execution_arn = _start_external_execution(ctx, target, execution_name, external_input)

    # 4. Register the async job so the completion router resumes this step.
    # Completion correlates on the media-lake.nodes source with
    # job_id == execution_name (the webhook/bridge reports it back).
    try:
        submit_async_job(
            ctx,
            job_type="media-lake.nodes",
            external_ref=execution_name,
            timeout_s=timeout_seconds,
            metadata={
                "node": "external-sfn-step",
                "target_id": target["target_id"],
                "target_name": target["name"],
                "external_execution_arn": external_execution_arn,
                "validate_output": validate_output,
            },
        )
    except DuplicateAsyncJobError:
        # Retry of an already-registered run — the first registration's token
        # holds the park; nothing more to do.
        ctx.logger.info(
            "external-sfn-step: pending job already registered (idempotent retry)",
            extra={"execution_name": execution_name},
        )

    return NodeOutput(
        data={
            "target_registration_id": target["target_id"],
            "target_name": target["name"],
            "execution_name": execution_name,
            "external_execution_arn": external_execution_arn,
            "timeout_seconds": timeout_seconds,
            "validate_output": validate_output,
            "status": "submitted",
        },
    )


def _render_input_template(
    template: dict[str, Any],
    source_data: dict[str, Any],
) -> dict[str, Any]:
    """Simple template rendering: substitute {{field}} references in string values.

    The source is passed through the trigger-envelope spelling shim first. A
    ``trigger-output/2`` envelope spells the asset id ``assetId`` and also carries
    it at ``subject.assetId``, while every shipped ``input_template`` asks for
    ``{{asset_id}}`` — the spelling the payload used before the envelope was
    standardized. The lookup missed and, because an unresolved reference is left
    VERBATIM (deliberately — see ``_resolve``), the literal ``"{{asset_id}}"``
    travelled onwards as data.

    That is not cosmetic here: ``uuid`` in the template is what
    ``_stage_input_object`` uses as the ``stage_id`` and what the external
    machine's own output prefix is built from. With the literal in place, EVERY
    asset and every re-run staged to and wrote at the same key — each run
    silently overwriting the previous run's results, with no step reporting a
    failure. On a connector ingest the key was:
    ``s3://…/media-lake-staging/default/{{asset_id}}/example.mp4``.

    The shim is applied to the whole source rather than special-casing
    ``asset_id`` so ``origin.triggered_by`` and friends resolve by the same rule,
    and it is the resolver's own function so the two surfaces cannot disagree
    about what a field is called.
    """
    import re

    if str(source_data.get("schema") or "").startswith("trigger-output/"):
        source_data = with_trigger_spelling_aliases(source_data)

    pattern = re.compile(r"\{\{([a-zA-Z0-9_.]+)\}\}")

    def _resolve(value: Any) -> Any:
        if isinstance(value, str):
            match = pattern.fullmatch(value)
            if match:
                path = match.group(1).split(".")
                current: Any = source_data
                for part in path:
                    if isinstance(current, dict):
                        current = current.get(part)
                    else:
                        return value
                return current if current is not None else value
            return pattern.sub(lambda m: str(_path_resolve(source_data, m.group(1))), value)
        if isinstance(value, dict):
            return {k: _resolve(v) for k, v in value.items()}
        if isinstance(value, list):
            return [_resolve(item) for item in value]
        return value

    return _resolve(template)


def _path_resolve(data: dict[str, Any], path: str) -> Any:
    parts = path.split(".")
    current: Any = data
    for part in parts:
        if isinstance(current, dict):
            current = current.get(part, "")
        else:
            return ""
    return current if current is not None else ""
