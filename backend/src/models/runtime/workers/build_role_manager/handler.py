"""``modelctl-build-role-manager``.

Invoked only by the ``modelctl-build`` state machine (``create``, just before the staging
``StartBuild``) and the finalizer (``delete``, after verification or failure)::

    {"action": "create", "runId", "installationId", "version", ...}  -> {roleName, roleArn}
    {"action": "create-preflight", "runId", "preflightId", "withToken"} -> {roleName, roleArn}
    {"action": "delete", "roleName"}                                  -> {roleName, deleted}

Its IAM can create, tag, policy and delete only ``{prefix}-{env}-modelctl-build-*`` roles,
``CreateRole`` only with the runtime boundary, and it can never pass, assume or change a
boundary. All AWS calls live in :mod:`...infra.build_roles`.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger
from aws_lambda_powertools.utilities.typing import LambdaContext
from pydantic import BaseModel, ConfigDict, Field

from ...infra.build_roles import BuildRoleManager, BuildRoleSettings

__all__ = ["CreateEvent", "CreatePreflightEvent", "DeleteEvent", "handler", "manager"]

logger = Logger()


class CreateEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    action: str = Field(pattern=r"^create$")
    run_id: str = Field(alias="runId", pattern=r"^[A-Za-z0-9_-]{1,80}$")
    installation_id: str = Field(alias="installationId", min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=128)
    #: A gated Hub model's staging run: the resolver decided it.
    with_token: bool = Field(default=False, alias="withToken")


class CreatePreflightEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    action: str = Field(pattern=r"^create-preflight$")
    run_id: str = Field(alias="runId", pattern=r"^[A-Za-z0-9_-]{1,80}$")
    preflight_id: str = Field(alias="preflightId", pattern=r"^[0-9A-HJKMNP-TV-Z]{26}$")
    with_token: bool = Field(alias="withToken")


class DeleteEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    action: str = Field(pattern=r"^delete$")
    role_name: str = Field(alias="roleName", min_length=1, max_length=64)


_manager: BuildRoleManager | None = None


def manager() -> BuildRoleManager:
    """The manager bound to this function's environment, built on first use."""
    global _manager
    if _manager is None:
        _manager = BuildRoleManager(
            BuildRoleSettings.from_env(os.environ),
            registry_table=os.environ["MODELS_RUNTIME_TABLE_NAME"],
        )
    return _manager


@logger.inject_lambda_context(log_event=False)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    action = event.get("action") if isinstance(event, dict) else None
    if action == "create":
        create = CreateEvent.model_validate(event)
        return manager().create(
            run_id=create.run_id,
            installation_id=create.installation_id,
            version=create.version,
            with_token=create.with_token,
        )
    if action == "create-preflight":
        pre = CreatePreflightEvent.model_validate(event)
        return manager().create_preflight(
            run_id=pre.run_id, preflight_id=pre.preflight_id, with_token=pre.with_token
        )
    if action == "delete":
        return manager().delete(DeleteEvent.model_validate(event).role_name)
    raise ValueError(f"build role manager: unknown action {action!r}")
