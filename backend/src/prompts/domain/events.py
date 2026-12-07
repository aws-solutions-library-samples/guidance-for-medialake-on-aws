"""Prompt Service domain events — pure Python, no AWS imports.

Published on source ``media-lake.prompts`` with PascalCase detail-types and
snake_case detail keys. ``publish_event`` auto-injects ``event_id``,
``timestamp``, ``correlation_id`` and ``performed_by`` from the request context.

"""

from dataclasses import dataclass, field


@dataclass
class PromptCreated:
    """Published when a new prompt is created."""

    prompt_id: str = ""
    tenant_id: str = ""
    name: str = ""
    category: str = ""
    team_id: str | None = None
    created_by: str = ""
    source: str = field(default="media-lake.prompts", init=False)
    detail_type: str = field(default="PromptCreated", init=False)


@dataclass
class PromptUpdated:
    """Published when prompt catalog metadata changes."""

    prompt_id: str = ""
    tenant_id: str = ""
    updated_fields: list[str] = field(default_factory=list)
    updated_by: str = ""
    source: str = field(default="media-lake.prompts", init=False)
    detail_type: str = field(default="PromptUpdated", init=False)


@dataclass
class PromptArchived:
    """Published when a prompt is archived (soft-deleted)."""

    prompt_id: str = ""
    tenant_id: str = ""
    team_id: str | None = None
    archived_by: str = ""
    source: str = field(default="media-lake.prompts", init=False)
    detail_type: str = field(default="PromptArchived", init=False)


@dataclass
class PromptRestored:
    """Published when an archived prompt is restored."""

    prompt_id: str = ""
    tenant_id: str = ""
    restored_by: str = ""
    source: str = field(default="media-lake.prompts", init=False)
    detail_type: str = field(default="PromptRestored", init=False)


@dataclass
class PromptVersionPublished:
    """Published when a draft is frozen into a new immutable version.

    Carries the derived capability requirements and modalities so downstream
    consumers (the Models Service destination catalog, the search index) can
    reason about what the version needs without calling back into the Prompt
    Service.
    """

    prompt_id: str = ""
    tenant_id: str = ""
    version: int = 0
    category: str = ""
    input_modalities: list[str] = field(default_factory=list)
    output_modalities: list[str] = field(default_factory=list)
    capability_requirements: dict[str, bool] = field(default_factory=dict)
    pass_count: int = 1
    published_by: str = ""
    # schema_version 2 (additive): the prompt's name for pickers, and the
    # digest of the version's content, which the agents domain checks the copy
    # it makes at agent and skill publish against.
    name: str = ""
    content_digest: str = ""
    source: str = field(default="media-lake.prompts", init=False)
    detail_type: str = field(default="PromptVersionPublished", init=False)


@dataclass
class PromptVersionDeprecated:
    """Published when a published version is deprecated."""

    prompt_id: str = ""
    tenant_id: str = ""
    version: int = 0
    deprecated_by: str = ""
    source: str = field(default="media-lake.prompts", init=False)
    detail_type: str = field(default="PromptVersionDeprecated", init=False)


@dataclass
class PromptAliasUpdated:
    """Published when an alias pointer changes (audit only — not cache invalidation)."""

    prompt_id: str = ""
    tenant_id: str = ""
    alias: str = ""
    previous_version: int | None = None
    new_version: int | None = None
    performed_by: str = ""
    source: str = field(default="media-lake.prompts", init=False)
    detail_type: str = field(default="PromptAliasUpdated", init=False)


@dataclass
class PromptCompiled:
    """Published when a published version is compiled into IR for invocation.

    The usage-attribution signal on the Prompt Service side of the boundary. The
    Models Service publishes ``ModelInvoked`` carrying the same ``prompt_id`` so
    the two can be joined without either service reaching into the other.
    """

    prompt_id: str = ""
    tenant_id: str = ""
    version: int = 0
    alias: str | None = None
    estimated_tokens: int = 0
    redacted_slot_count: int = 0
    requested_by: str = ""
    source: str = field(default="media-lake.prompts", init=False)
    detail_type: str = field(default="PromptCompiled", init=False)
