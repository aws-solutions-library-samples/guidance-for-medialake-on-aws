"""The ``modelctl-build`` state machine's input and step payloads.

``modelctl-api`` starts one execution per ArtifactSet an install or upgrade needs, named by
``runId``, with :class:`BuildRequest` as its input. The resolver, role manager and
finalizer each receive that request plus their own fields; the state machine only
carries values between them.

Pure Python: pydantic models and the deterministic run ID.
"""

from __future__ import annotations

import hashlib
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..state.placement import parse_image_key

__all__ = [
    "BuildOperation",
    "BuildRequest",
    "ImagePlan",
    "build_run_id",
]

_ID = {"min_length": 1, "max_length": 128}


class BuildOperation(StrEnum):
    INSTALL = "install"
    UPGRADE = "upgrade"


class _Camel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class BuildRequest(_Camel):
    """``{installationId, version, profile, imageKeys[], runId, deploymentIds[], operation}``."""

    installation_id: str = Field(alias="installationId", **_ID)
    version: str = Field(alias="version", **_ID)
    profile: str = Field(alias="profile", **_ID)
    image_keys: list[str] = Field(alias="imageKeys", min_length=1)
    run_id: str = Field(alias="runId", pattern=r"^[A-Za-z0-9_-]{1,80}$")
    deployment_ids: list[str] = Field(alias="deploymentIds", default_factory=list)
    operation: BuildOperation

    @field_validator("image_keys")
    @classmethod
    def _keys(cls, value: list[str]) -> list[str]:
        for key in value:
            parse_image_key(key)
        return sorted(set(value))

    def as_input(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)

    @classmethod
    def from_event(cls, event: dict[str, Any]) -> BuildRequest:
        """The request fields of a step event (which also carries step-specific keys)."""
        fields = {f.alias or name for name, f in cls.model_fields.items()}
        return cls.model_validate({k: v for k, v in event.items() if k in fields})


class ImagePlan(_Camel):
    """One image key the Map state builds (``build``) or skips."""

    image_key: str = Field(alias="imageKey")
    contract: str
    arch: str
    image_id: str | None = Field(default=None, alias="imageId")
    image_version: str | None = Field(default=None, alias="imageVersion")
    source_hash: str | None = Field(default=None, alias="sourceHash")
    tag: str | None = None
    build: bool


def build_run_id(
    operation: str, installation_id: str, version: str, profile: str, idempotency_key: str
) -> str:
    """Deterministic per confirmed request: a replay names the same execution (idempotent).

    ``b`` + 40 hex characters: a valid Step Functions execution name, S3 key segment and
    CodeBuild idempotency token.
    """
    material = "|".join((operation, installation_id, version, profile, idempotency_key))
    return "b" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:40]
