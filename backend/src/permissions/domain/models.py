"""Permissions domain models — pure Python, no AWS imports.

Models inherit from ``InternalModel`` (snake_case, no alias generator),
which is the canonical base class for storage/domain entities. See
``layers/shared-utilities/python/shared_utilities/models.py``.

, Permissions is a Simple_Domain:
no ``from_dynamo_item`` is required — the repository calls
``Model.model_validate(item)`` directly and ``InternalModel.extra="ignore"``
drops ``PK``/``SK``/``GSI*`` attributes automatically.
"""

from enum import StrEnum

from pydantic import Field

from shared_utilities.metadata_grants import MetadataGrant
from shared_utilities.models import InternalModel
from shared_utilities.pipeline_grants import PipelineGrant


class PermissionSetStatus(StrEnum):
    """Valid lifecycle statuses for a permission set."""

    ACTIVE = "active"
    ARCHIVED = "archived"


class PrincipalType(StrEnum):
    """Subject types a permission set can be assigned to.

    The assignment mechanism is subject-type-agnostic: it is
    keyed on a ``(principal_type, principal_id)`` abstraction so that introducing
    team assignment vs. user assignment — and, later, any new subject type
     — is a new binding rather than a parallel code path. ``USER`` and
    ``TEAM`` are implemented today; both flow through the same generalized
    assign/unassign/guard path.

    The value is the UPPERCASE token embedded in the structural DynamoDB keys
    (``TENANT#{t}#USER#{id}`` / ``TENANT#{t}#TEAM#{name}`` and the ``GSI2SK``
    ``USER#{id}`` / ``TEAM#{name}``), so it doubles as the storage discriminator.
    """

    USER = "USER"
    TEAM = "TEAM"


class SystemPermissionSetIds:
    """Well-known IDs for the immutable system permission sets.

    ``PLATFORM_OPERATORS`` exists only in the ``default`` tenant.
    """

    VIEWER = "system-viewer"
    EDITOR = "system-editor"
    ADMIN = "tenant-administrators"
    PLATFORM_OPERATORS = "platform-operators"

    @classmethod
    def all_ids(cls) -> set[str]:
        """Return the set of all system permission set IDs."""
        return {cls.VIEWER, cls.EDITOR, cls.ADMIN, cls.PLATFORM_OPERATORS}


class PermissionSet(InternalModel):
    """A named collection of permission strings with allow/deny values.

    Storage shape is pure snake_case. The API boundary (``json_response()``)
    converts keys to camelCase at the wire level — domain/infra code never
    sees camelCase.
    """

    permission_set_id: str
    tenant_id: str
    name: str
    description: str = ""
    permissions: dict[str, bool] = Field(default_factory=dict)
    # Per-action pipeline grants. Each grant confers a
    # subset of the 8 pipeline actions (view|edit|deploy|test|trigger|promote|
    # abort_redrive|delete) over individual pipeline ids and/or tag values.
    # Deny-by-default is absolute — a principal with no matching grant sees
    # nothing (including view). The shared vocabulary/matcher lives in
    # ``shared_utilities.pipeline_grants`` (one source for authorize() and the
    # permission filter compiler).
    pipeline_grants: list[PipelineGrant] = Field(default_factory=list)
    # Schema Service: per-action metadata grants. Each grant confers a
    # subset of the 3 metadata actions (write|promote|rollback) over named
    # namespaces (or ``["*"]``), optionally narrowed to scopes (asset|entity|
    # relationship|collection). Deny-by-default and strictly tenant-bound; the
    # shared vocabulary/matcher lives in ``shared_utilities.metadata_grants``
    # (one source for scope owners and any filter compiler). Mutating this field
    # requires the dedicated ``permissions:manage_metadata_grants`` action
    # — bare ``permissions:update`` is never sufficient.
    metadata_grants: list[MetadataGrant] = Field(default_factory=list)
    status: PermissionSetStatus = PermissionSetStatus.ACTIVE
    version: int = 1
    created_by: str = ""
    updated_by: str = ""
    created_at: str = ""
    updated_at: str = ""
    archived_at: str | None = None
    scheduled_purge_at: str | None = None

    @property
    def is_system_set(self) -> bool:
        """Check if this is a protected system permission set."""
        return self.permission_set_id in SystemPermissionSetIds.all_ids()
