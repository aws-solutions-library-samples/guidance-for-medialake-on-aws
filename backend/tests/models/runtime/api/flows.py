"""Request builders and short flows shared by the task 1.5 route tests (importable)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

from models.runtime.infra.runtime_table import RuntimeTable, _marshal, _values, model_pk
from models.runtime.state.enums import DeploymentStatus, RolloutStatus

from ..state_builders import NOW
from .conftest import MOSS_ID, PLATFORM_ADMIN, V1, V2

PREVIEWS = "/models/runtime/placement-previews"
INSTALL = "/models/runtime/install"
SM = "sagemaker-async"
SM_IMAGE = "sagemaker-serving-v1#amd64"

Invoke = Callable[..., dict[str, Any]]


def member(**update: Any) -> dict[str, Any]:
    return {
        "locationId": "home",
        "profile": "package",
        "driver": SM,
        "imageKey": SM_IMAGE,
        **update,
    }


def source(version: str = V1, **update: Any) -> dict[str, Any]:
    return {"type": "package", "modelId": MOSS_ID, "version": version, **update}


def install_preview_body(*, placement: dict[str, Any] | None = None, **update: Any) -> dict:
    return {
        "operation": "install",
        "source": source(),
        "placement": placement or {"strategy": "single", "members": [member()]},
        **update,
    }


def create_preview(invoke: Invoke, body: dict[str, Any] | None = None) -> dict[str, Any]:
    resp = invoke("POST", PREVIEWS, permissions=PLATFORM_ADMIN, body=body or install_preview_body())
    assert resp["statusCode"] == 201, resp
    return resp["body"]["data"]


def install(invoke: Invoke, key: str | None = "idem-install-1", **body: Any) -> dict[str, Any]:
    """Preview, then install: the 202 response."""
    preview_id = body.pop("preview_id", None) or create_preview(invoke)["previewId"]
    resp = invoke(
        "POST",
        INSTALL,
        permissions=PLATFORM_ADMIN,
        key=key,
        body={"previewId": preview_id, "source": body.pop("source", source()), **body},
    )
    return resp


def installed(invoke: Invoke, key: str = "idem-install-1") -> dict[str, Any]:
    resp = install(invoke, key)
    assert resp["statusCode"] == 202, resp
    return resp["body"]["data"]


def upgrade_preview(invoke: Invoke, iid: str, version: str = V2) -> dict[str, Any]:
    return create_preview(
        invoke, {"operation": "upgrade", "installationId": iid, "targetVersion": version}
    )


def upgrade(
    invoke: Invoke,
    iid: str,
    preview_id: str,
    *,
    key: str | None = "idem-upgrade-1",
    version: str = V2,
) -> dict[str, Any]:
    return invoke(
        "POST",
        f"/models/runtime/{iid}/upgrade",
        permissions=PLATFORM_ADMIN,
        key=key,
        body={"previewId": preview_id, "targetVersion": version},
    )


# -- worker stand-ins: state the real deploy_model would have reached ------------------


def close_rollouts(
    table: RuntimeTable, iid: str, to: RolloutStatus = RolloutStatus.COMPLETED
) -> None:
    for r in table.rollouts_open(iid):
        table.transition_rollout(iid, r.rollout_id, expected=(r.status,), to=to, now=NOW)


def ready(table: RuntimeTable, iid: str) -> None:
    """The install's Deployment is serving its version and its Rollout ``completed``."""
    for d in table.read_model(iid).deployments:
        table.transition_deployment(
            iid,
            d.deployment_id,
            expected=(d.status,),
            to=DeploymentStatus.READY,
            now=NOW,
            set_fields={"current_version": d.desired_version},
        )
    close_rollouts(table, iid)


def fail_deployments(table: RuntimeTable, iid: str) -> None:
    for d in table.read_model(iid).deployments:
        table.transition_deployment(
            iid,
            d.deployment_id,
            expected=(d.status,),
            to=DeploymentStatus.FAILED,
            now=NOW,
            error_code="PROVISION_FAILED",
        )


def bump(table: RuntimeTable, pk: str, sk: str, attr: str = "record_version") -> None:
    """Change a record the way a concurrent writer would (its version moves)."""
    table.client.update_item(
        TableName=table.table_name,
        Key=_marshal({"PK": pk, "SK": sk}),
        UpdateExpression=f"ADD {attr} :one",
        ExpressionAttributeValues=_values({":one": 1}),
    )


def rotate_token(table: RuntimeTable, iid: str) -> None:
    table.client.update_item(
        TableName=table.table_name,
        Key=_marshal({"PK": model_pk(iid), "SK": "MODEL"}),
        UpdateExpression="SET version_token = :t",
        ExpressionAttributeValues=_values({":t": "01JZZZZZZZZZZZZZZZZZZZZZZZ"}),
    )


HOUR = timedelta(hours=1)
