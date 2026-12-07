"""Fleet redeploy — redeploy every deployed pipeline, then report how they finished.

Invoked synchronously by the service-identity migration
(``infra/custom_resources/service_identity_migration``) at the end of a deploy:

* ``{"action": "start", "actor": "<who>"}`` — every ``deployed`` pipeline of every
  tenant gets exactly what ``POST /pipelines/{id}/deploy`` does: the optimistic lock
  (``deployed`` → ``initializing`` with a rotated ``version_token``) and an
  asynchronous invoke of the Deploy Lambda with ``action=deploy``. Returns the
  pipelines it started and the ones it skipped (a lost lock race means someone
  else is deploying it already, which reaches the same end).
* ``{"action": "status", "pipelines": [{"tenantId", "pipelineId"}, ...]}`` — each
  one's current status, so the caller can wait for them to settle.

Why a redeploy: a pipeline's node and trigger Lambdas carry the layer versions and
trigger artifact they were deployed with, so a platform change that lives in those
(the node middleware's signed identity proof is the case that needs this) reaches
a running pipeline only when it is redeployed. The redeploy diff engine already
detects a platform-layer bump; this worker only fans the trigger out.

"""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from aws_lambda_powertools.utilities.typing import LambdaContext

logger = Logger()

PIPELINES_TABLE = os.environ.get("PIPELINES_TABLE", "")
DEPLOY_PIPELINE_FN_ARN = os.environ.get("DEPLOY_PIPELINE_FN_ARN", "")

#: The status a pipeline must hold to be redeployed here — the same set the
#: redeploy route accepts minus ``draft`` (nothing deployed) and ``failed``
#: (its last deploy did not finish; a redeploy would repeat it unattended).
_REDEPLOYABLE = "deployed"

_repo: Any = None
_lambda: Any = None


def _repository() -> Any:
    global _repo  # noqa: PLW0603
    if _repo is None:
        from infra.repositories import PipelineRepository

        _repo = PipelineRepository(PIPELINES_TABLE)
    return _repo


def _lambda_client() -> Any:
    global _lambda  # noqa: PLW0603
    if _lambda is None:
        _lambda = boto3.client("lambda")
    return _lambda


def _deployed_pipelines(table: Any) -> list[dict[str, Any]]:
    """``(tenant, pipeline, token)`` of every deployed pipeline row (filtered scan)."""
    rows: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {
        "FilterExpression": "#t = :pipeline AND #s = :deployed",
        "ExpressionAttributeNames": {"#t": "type", "#s": "status"},
        "ExpressionAttributeValues": {":pipeline": "PIPELINE", ":deployed": _REDEPLOYABLE},
        "ProjectionExpression": "tenant_id, pipeline_id, version_token",
    }
    while True:
        page = table.scan(**kwargs)
        rows.extend(page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            return rows
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def start(actor: str) -> dict[str, Any]:
    """Lock and redeploy every deployed pipeline; never raises for one pipeline."""
    if not DEPLOY_PIPELINE_FN_ARN:
        raise RuntimeError("DEPLOY_PIPELINE_FN_ARN is not configured")
    repo = _repository()
    started: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []
    for row in _deployed_pipelines(repo._table):  # noqa: SLF001 — same module family
        tenant_id = str(row.get("tenant_id") or "")
        pipeline_id = str(row.get("pipeline_id") or "")
        token = str(row.get("version_token") or "")
        ref = {"tenantId": tenant_id, "pipelineId": pipeline_id}
        if not (tenant_id and pipeline_id):
            continue
        new_token = str(uuid.uuid4())
        try:
            repo.conditional_update_status(
                tenant_id,
                pipeline_id,
                expected_token=token,
                expected_status=_REDEPLOYABLE,
                new_status="initializing",
                new_version_token=new_token,
            )
        except repo.ConditionalCheckFailed:
            skipped.append({**ref, "reason": "lock_conflict"})
            continue
        try:
            _lambda_client().invoke(
                FunctionName=DEPLOY_PIPELINE_FN_ARN,
                InvocationType="Event",
                Payload=json.dumps(
                    {
                        "action": "deploy",
                        "pipeline_id": pipeline_id,
                        "tenant_id": tenant_id,
                        "version_token": new_token,
                        "user_id": actor,
                    }
                ).encode("utf-8"),
            )
        except Exception:  # noqa: BLE001 — one pipeline never stops the fleet
            # Nothing was redeployed: the pipeline's last deployment is still the one
            # running, so put the status back rather than strand it in initializing
            # (which the migration would otherwise wait on until it times out).
            logger.exception("Deploy invoke failed", extra={"pipeline_id": pipeline_id})
            repo.update_status(tenant_id, pipeline_id, _REDEPLOYABLE)
            skipped.append({**ref, "reason": "invoke_failed"})
            continue
        started.append(ref)
    logger.info(
        "Fleet redeploy started",
        extra={"started": len(started), "skipped": len(skipped), "actor": actor},
    )
    return {"started": started, "skipped": skipped}


def status(pipelines: list[dict[str, Any]]) -> dict[str, Any]:
    """Current status of each named pipeline (``missing`` when it is gone)."""
    repo = _repository()
    out: list[dict[str, str]] = []
    for ref in pipelines:
        tenant_id = str(ref.get("tenantId") or "")
        pipeline_id = str(ref.get("pipelineId") or "")
        pipeline = repo.get(tenant_id, pipeline_id) if tenant_id and pipeline_id else None
        out.append(
            {
                "tenantId": tenant_id,
                "pipelineId": pipeline_id,
                "status": pipeline.status.value if pipeline else "missing",
            }
        )
    return {"pipelines": out}


def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    action = (event or {}).get("action")
    if action == "start":
        return start(str(event.get("actor") or "fleet-redeploy"))
    if action == "status":
        return status(list(event.get("pipelines") or []))
    return {"error": f"unknown action {action!r}"}
