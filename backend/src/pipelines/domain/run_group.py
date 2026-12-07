"""Run-group domain model — the durable record of a bin action.

A run group is the ONLY server-side artifact of an Asset Bin action (the
bin itself is browser-local, no bin API exists). The record is a
``RUNGROUP#{id}`` header plus one ``RUNGROUP#{id}#SUBJECT#{ref_key}`` row per subject
(see ``infra.run_group_repository``), together holding:

- a **subject manifest** — every subject with its own start status
  (``pending`` → ``started`` | ``failed_start``), and
- **immutable run parameters** written exactly once at creation: the
  alias-resolved ``pipeline_version_id`` (frozen — retry NEVER re-resolves the
  alias), ``environment_id``, and validated secret-free ``trigger_form_values``.

Ownership:
- the run-group start API is the **sole creator** of the record;
- the trigger worker is the **sole transition writer** of per-asset statuses
  (conditional ``pending→started`` / ``pending→failed_start``; any message whose
  asset is not ``pending`` is dropped — duplicate delivery starts nothing twice);
- the retry-failed-starts API transitions exactly ``failed_start→pending``
  conditionally and re-enqueues from the record's frozen parameters.

Counts are views computed from the manifest + the executions projection —
never stored.

"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import Field

from shared_utilities.models import InternalModel


class RunGroupAssetStatus(StrEnum):
    """Per-asset start status inside a run group (state machine).

    This is the START state machine only — it answers "did my forty start",
    not "did they finish". Execution outcomes live on the executions
    projection, keyed back via ``run_group_id``.
    """

    PENDING = "pending"
    STARTED = "started"
    FAILED_START = "failed_start"


class RunGroupSubject(InternalModel):
    """One subject's entry in the run-group manifest.

    ``ref`` is the platform reference the run acts on — an asset, an asset segment
    (asset + extent, with optional row provenance and pinned lane versions) or an
    entity — stored WHOLE so a retry replays exactly it. ``ref_key`` is its canonical
    key and the manifest map key; ``asset_type`` is the owning asset's type, carried for
    display only (it is never identity).
    """

    ref: dict[str, Any]
    ref_key: str
    asset_type: str | None = None
    #: An entity subject's entity type (``person``, ``location``); display only.
    entity_type: str | None = None
    status: RunGroupAssetStatus = RunGroupAssetStatus.PENDING
    # Written by the trigger worker on ``pending→started`` (the execution the
    # subject's start produced) or ``pending→failed_start`` (the error class).
    execution_id: str | None = None
    error_class: str | None = None
    # Settlement (``domain.batch_settlement``): how the subject's run ENDED —
    # ``succeeded`` | ``failed`` | ``failed_start`` — written once by the settlement
    # consumer; ``None`` while the run is pending or in flight.
    outcome: str | None = None

    @property
    def asset_id(self) -> str | None:
        """The owning asset id (``None`` for an entity subject)."""
        value = self.ref.get("assetId")
        return str(value) if value else None

    @property
    def kind(self) -> str:
        return str(self.ref.get("kind") or "")

    def resource_view(self) -> dict[str, Any] | None:
        """The subject as a typed Bin resource with its start state, or ``None``.

        Assets and entities have a resource form (``{resourceKind, id, resourceType}``);
        an asset segment is a place on an asset, not a resource, so it has none.
        """
        if self.kind == "asset" and self.ref.get("assetId"):
            view: dict[str, Any] = {"resource_kind": "asset", "id": str(self.ref["assetId"])}
            if self.asset_type:
                view["resource_type"] = self.asset_type
        elif self.kind == "entity" and self.ref.get("entityId"):
            view = {"resource_kind": "entity", "id": str(self.ref["entityId"])}
            if self.entity_type:
                view["resource_type"] = self.entity_type
        else:
            return None
        view["status"] = self.status.value
        if self.execution_id:
            view["execution_id"] = self.execution_id
        if self.error_class:
            view["error_class"] = self.error_class
        return view


class RunGroup(InternalModel):
    """The ``RUNGROUP#{id}`` aggregate — manifest + immutable run parameters."""

    run_group_id: str
    tenant_id: str
    pipeline_id: str
    pipeline_name: str = ""
    # Immutable run parameters — written once at creation, never
    # updated. ``pipeline_version_id`` is the alias-resolved target (a
    # published SFN version ARN when available); retry re-enqueues from THESE
    # values and never re-resolves the alias.
    pipeline_version_id: str = ""
    environment_id: str = ""
    trigger_form_values: dict[str, Any] = Field(default_factory=dict)
    subjects: list[RunGroupSubject] = Field(default_factory=list)
    # Audit: the initiating user.
    created_by: str = ""
    created_at: str = ""
    # The creator's permission scopes at creation (``domain.batch_settlement``). A
    # downstream node acting on the creator's behalf (request-download) asserts
    # these; the authorizer intersects them with the service ceiling, so a user who
    # lost a permission mid-run is refused at the step, never widened by the snapshot.
    permissions_snapshot: list[str] = Field(default_factory=list)
    # Settlement: how many members have an outcome, and when the last one landed.
    terminal_count: int = 0
    settled_at: str = ""
    batch_state: str = "open"

    def counts(self) -> dict[str, int]:
        """Status-bucket counts over the manifest (a view — never stored)."""
        buckets = {status.value: 0 for status in RunGroupAssetStatus}
        for subject in self.subjects:
            buckets[subject.status.value] += 1
        return buckets

    @property
    def is_settled(self) -> bool:
        return bool(self.settled_at)

    def subject(self, ref_key: str) -> RunGroupSubject | None:
        """Return the manifest entry for ``ref_key``, or ``None``."""
        for entry in self.subjects:
            if entry.ref_key == ref_key:
                return entry
        return None


def build_trigger_envelope(
    run_group: RunGroup,
    subject: RunGroupSubject,
    *,
    execution_name: str,
    correlation_id: str = "",
) -> dict[str, Any]:
    """Build the pinned per-subject message envelope.

    Every enqueued message carries the FROZEN parameters from the record —
    ``{runGroupId, subjectKey, pipelineId, pipelineVersionId, environmentId,
    triggerFormValues}`` — so a later retry replays the exact same pin even if
    the alias has moved (proven by the alias-move test). ``subject_key`` is what the
    trigger worker transitions in the manifest; ``asset_id`` is the owning asset, kept
    for the compound-trigger path and for logs.
    """
    detail: dict[str, Any] = {
        "tenant_id": run_group.tenant_id,
        "pipeline_id": run_group.pipeline_id,
        "run_group_id": run_group.run_group_id,
        "subject_key": subject.ref_key,
        "pipeline_version_id": run_group.pipeline_version_id,
        "environment_id": run_group.environment_id,
        "trigger_form_values": run_group.trigger_form_values,
        "input_subjects": [dict(subject.ref)],
        "execution_name": execution_name,
    }
    if subject.asset_id:
        detail["asset_id"] = subject.asset_id
    if correlation_id:
        detail["correlation_id"] = correlation_id
    return detail
