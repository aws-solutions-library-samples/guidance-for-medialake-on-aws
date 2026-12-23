"""Prompt Service domain events — pure Python, no AWS imports.

Published on source ``media-lake.prompts`` with PascalCase detail-types and
snake_case detail keys. ``publish_event`` auto-injects ``event_id``,
``timestamp``, ``correlation_id`` and ``performed_by`` from the request context.

"""

from dataclasses import dataclass, field
from typing import ClassVar


@dataclass
class PromptCreated:
    """Published when a new prompt is created."""

    prompt_id: str = ""
    tenant_id: str = ""
    name: str = ""
    prompt_type: str = "standard"
    team_id: str | None = None
    created_by: str = ""
    source: str = field(default="media-lake.prompts", init=False)
    detail_type: str = field(default="PromptCreated", init=False)

    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "prompt",
        "resource_id": "prompt_id",
        "resource_label": "name",
        "actor_id": "created_by",
    }


@dataclass
class PromptUpdated:
    """Published when prompt catalog metadata changes."""

    prompt_id: str = ""
    tenant_id: str = ""
    updated_fields: list[str] = field(default_factory=list)
    updated_by: str = ""
    source: str = field(default="media-lake.prompts", init=False)
    detail_type: str = field(default="PromptUpdated", init=False)

    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "prompt",
        "resource_id": "prompt_id",
        "actor_id": "updated_by",
    }


@dataclass
class PromptArchived:
    """Published when a prompt is archived (soft-deleted)."""

    prompt_id: str = ""
    tenant_id: str = ""
    team_id: str | None = None
    archived_by: str = ""
    source: str = field(default="media-lake.prompts", init=False)
    detail_type: str = field(default="PromptArchived", init=False)

    activity: ClassVar[dict] = {
        "action": "archived",
        "resource_type": "prompt",
        "resource_id": "prompt_id",
        "actor_id": "archived_by",
    }


@dataclass
class PromptRestored:
    """Published when an archived prompt is restored."""

    prompt_id: str = ""
    tenant_id: str = ""
    restored_by: str = ""
    source: str = field(default="media-lake.prompts", init=False)
    detail_type: str = field(default="PromptRestored", init=False)

    activity: ClassVar[dict] = {
        "action": "restored",
        "resource_type": "prompt",
        "resource_id": "prompt_id",
        "actor_id": "restored_by",
    }


@dataclass
class PromptVersionPublished:
    """Published when a draft is frozen into a new immutable version.

    Carries the semantic ``version`` and its ``bump``, the prompt type and what it
    produces, so consumers (the Templates lineage worker, the search index) can
    reason about the version without calling back into the Prompt Service.
    """

    prompt_id: str = ""
    tenant_id: str = ""
    version: str = ""
    bump: str = ""
    prompt_type: str = "standard"
    produces: str = "text"
    input_modalities: list[str] = field(default_factory=list)
    pass_count: int = 0
    published_by: str = ""
    #: The prompt's display name at publish, for consumers that label the version.
    name: str = ""
    content_digest: str = ""
    source_template_version: str | None = None
    source: str = field(default="media-lake.prompts", init=False)
    detail_type: str = field(default="PromptVersionPublished", init=False)

    activity: ClassVar[dict] = {
        "action": "published",
        "resource_type": "prompt",
        "resource_id": "prompt_id",
        "resource_label": "name",
        "actor_id": "published_by",
    }


@dataclass
class PromptLabelMoved:
    """Published when a custom label is created, moved or deleted."""

    prompt_id: str = ""
    tenant_id: str = ""
    label: str = ""
    previous_version: str | None = None
    new_version: str | None = None
    performed_by: str = ""
    source: str = field(default="media-lake.prompts", init=False)
    detail_type: str = field(default="PromptLabelMoved", init=False)

    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "prompt_label",
        "resource_id": "prompt_id",
        "resource_label": "label",
        "actor_id": "performed_by",
    }


@dataclass
class PromptCompiled:
    """Published when a published version is compiled into IR for invocation.

    The usage-attribution signal on the Prompt Service side of the boundary. The
    Models Service publishes ``ModelInvoked`` carrying the same ``prompt_id`` so
    the two can be joined without either service reaching into the other.
    """

    prompt_id: str = ""
    tenant_id: str = ""
    version: str = ""
    label: str | None = None
    estimated_tokens: int = 0
    requested_by: str = ""
    source: str = field(default="media-lake.prompts", init=False)
    detail_type: str = field(default="PromptCompiled", init=False)

    # Per-invocation usage-attribution tick, not a user-managed lifecycle fact.
    activity: ClassVar[None] = None
