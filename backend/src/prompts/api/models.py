"""Pydantic request/response models for the Prompt Service v2 API.

Request models extend ``BaseRequest`` (camelCase aliases, ``extra="forbid"``).
Response models extend ``BaseResponse`` (camelCase aliases on declared fields).

Explicit models are used — rather than ``json_response(dict)`` auto case
conversion — because a prompt embeds user-authored JSON Schemas (``jsonSchema``,
``inputSchema``, ``fields``, the resolved output schema) whose property names must
**not** be camelCased. ``BaseRequest``/``BaseResponse`` translate declared field
names, and leave ``dict``-typed field *values* untouched. Recursive key
conversion cannot make that distinction, so it is never used on these payloads.

The request tree mirrors ``domain.models`` one-for-one: validating with nested
models means the camelCase→snake_case translation is Pydantic's job, and
``model_dump()`` hands the domain a payload it can validate directly.

"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import ConfigDict, Field

from shared_utilities.models import BaseRequest, BaseResponse

# ===========================================================================
# Shared value objects (request side)
# ===========================================================================


class SchemaRefRequest(BaseRequest):
    """A MAJOR-pinned reference to a Schema Service block."""

    block_id: str = Field(..., min_length=1, max_length=200)
    major: int = Field(..., ge=1)


class EntityRefRequest(BaseRequest):
    """A named visual-entity anchor."""

    name: str = Field(..., min_length=1, max_length=64)
    media_type: str = Field(default="image")
    media_url: str = Field(default="", max_length=2000)
    description: str = Field(default="", max_length=500)


class SegmentRequest(BaseRequest):
    """One ordered segment of a prompt."""

    # A segment body is authored content, not a form field: leading indentation
    # and a trailing newline are part of what the author wrote, so the inherited
    # whitespace stripping is switched off here.
    model_config = ConfigDict(str_strip_whitespace=False)

    segment_id: str = Field(default="", max_length=100)
    role: str = Field(default="user")
    content_type: str = Field(default="text")
    template_body: str = Field(default="", max_length=100_000)
    order: int = Field(default=0, ge=0)
    conditional: str | None = Field(default=None, max_length=500)
    cacheable: bool = Field(default=False)

    schema_ref: SchemaRefRequest | None = Field(default=None)
    render_as: str | None = Field(default=None)
    entity_refs: list[EntityRefRequest] = Field(default_factory=list, max_length=10)
    media_url: str | None = Field(default=None, max_length=2000)
    json_schema: dict[str, Any] | None = Field(default=None)


class TemplateVariableRequest(BaseRequest):
    """An import-time structural substitution."""

    name: str = Field(..., min_length=1, max_length=100)
    substitute_into: str = Field(..., min_length=1, max_length=200)
    value: Any | None = Field(default=None)
    description: str = Field(default="", max_length=500)
    required: bool = Field(default=True)
    frozen: bool = Field(default=True)


class SlotRequest(BaseRequest):
    """A render-time value injection."""

    name: str = Field(..., min_length=1, max_length=100)
    type: str = Field(default="string")
    source_binding: str = Field(default="user_input")
    pii_policy: str = Field(default="allow")
    required: bool = Field(default=False)
    default: Any | None = Field(default=None)
    description: str = Field(default="", max_length=500)
    max_length: int | None = Field(default=None, ge=1)
    max_tokens: int | None = Field(default=None, ge=1)
    allowed_values: list[Any] | None = Field(default=None)
    min: float | None = Field(default=None)
    max: float | None = Field(default=None)
    min_items: int | None = Field(default=None, ge=0)
    max_items: int | None = Field(default=None, ge=0)


class SchemaBindingRequest(BaseRequest):
    """The block a segment definition extracts into, by namespace (major optional)."""

    namespace: str = Field(..., min_length=1, max_length=200)
    major: int | None = Field(default=None, ge=1)
    block_id: str | None = Field(default=None, max_length=200)


class FieldGuidanceRequest(BaseRequest):
    """The model-facing instruction for one block field, and each value's meaning."""

    description: str = Field(default="", max_length=2000)
    # Opaque map — the keys are vocabulary values, never case-converted.
    values: dict[str, str] = Field(default_factory=dict)


class SegmentDefinitionRequest(BaseRequest):
    """One Pegasus-style segment definition."""

    name: str = Field(..., min_length=1, max_length=100)
    prompt: str = Field(default="", max_length=10_000)
    # Opaque field-shape map — property names are the author's, never converted.
    fields: dict[str, Any] = Field(default_factory=dict)
    time_ranges: list[dict[str, Any]] = Field(default_factory=list)
    max_tokens: int | None = Field(default=None, ge=1)
    schema_binding: SchemaBindingRequest | None = Field(default=None)
    # Keys are the block's payload names, never case-converted.
    field_guidance: dict[str, FieldGuidanceRequest | str] = Field(default_factory=dict)
    coverage: Literal["sparse", "partition"] = Field(default="sparse")


class OutputContractRequest(BaseRequest):
    """The prompt's output-conformance contract."""

    schema_ref: SchemaRefRequest | None = Field(default=None)
    json_schema: dict[str, Any] | None = Field(default=None)
    enforcement_mode: str = Field(default="native_structured_output")
    on_unsupported: str = Field(default="reject_destination")
    pass_count: int = Field(default=1, ge=1)
    segment_definitions: list[SegmentDefinitionRequest] = Field(default_factory=list, max_length=20)
    time_source: Literal["video_model", "transcript_cues"] = Field(default="video_model")


class HistoryPolicyRequest(BaseRequest):
    """How prior turns are folded in at render time."""

    kind: str = Field(default="none")
    window: int | None = Field(default=None, ge=1)


class ToolBindingRequest(BaseRequest):
    """A tool the prompt expects the destination to expose."""

    name: str = Field(..., min_length=1, max_length=100)
    description: str = Field(default="", max_length=1000)
    input_schema: dict[str, Any] | None = Field(default=None)
    schema_ref: SchemaRefRequest | None = Field(default=None)


class InvocationContextRequest(BaseRequest):
    """How the prompt expects to be invoked."""

    invocation_mode: str = Field(default="single_shot")
    history_policy: HistoryPolicyRequest = Field(default_factory=HistoryPolicyRequest)
    tool_bindings: list[ToolBindingRequest] = Field(default_factory=list, max_length=50)
    guardrail_ref: str | None = Field(default=None, max_length=200)


class ModalityIoRequest(BaseRequest):
    """Declared input/output modalities."""

    input: list[str] = Field(default_factory=list, max_length=10)
    output: list[str] = Field(default_factory=list, max_length=10)


# ===========================================================================
# Request models
# ===========================================================================


class DraftContentRequest(BaseRequest):
    """The editable content of a prompt draft (also used as the create draft).

    ``capability_requirements`` is deliberately absent: capabilities are *derived*
    from the content at publish time, never asserted by the author, so a prompt
    can never claim it does not need what it plainly uses.

    ``category`` and ``modality_io`` are the only required fields. This body is a
    *full replace*, so a default on either one turns an omission into a silent
    rewrite: a dropped ``category`` would re-file a video prompt as ``chat``, and a
    dropped ``modality_io`` would empty the modality lists that
    ``derive_capability_requirements`` reads — downgrading the derived capabilities
    and letting the capability gate route the prompt to a destination that cannot
    run it. Both fields are cheap for a client to send and impossible to infer, so
    an omission is a 422 rather than a guess.
    """

    category: str = Field(...)
    modality_io: ModalityIoRequest = Field(...)
    segments: list[SegmentRequest] = Field(default_factory=list, max_length=100)
    template_variables: list[TemplateVariableRequest] = Field(default_factory=list, max_length=50)
    slots: list[SlotRequest] = Field(default_factory=list, max_length=50)
    output_contract: OutputContractRequest | None = Field(default=None)
    invocation_context: InvocationContextRequest = Field(default_factory=InvocationContextRequest)
    metadata: dict[str, Any] = Field(default_factory=dict)


class CreatePromptRequest(BaseRequest):
    """Request body for ``POST /prompts``.

    ``slug`` is optional. Authored, it is the exact reference the prompt will
    answer to (``GET /prompts/{slug}``, a node's ``prompt.promptId``) and is
    refused if taken; omitted, one is derived from ``name`` and disambiguated.
    The grammar is validated here so a malformed slug is a request error, not a
    service round trip.
    """

    name: str = Field(..., min_length=1, max_length=100)
    slug: str | None = Field(
        default=None,
        min_length=1,
        max_length=60,
        pattern=r"^[a-z0-9](?:-?[a-z0-9]){0,59}$",
    )
    description: str = Field(default="", max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    team_id: str | None = Field(default=None)
    draft: DraftContentRequest | None = Field(default=None)


class UpdatePromptRequest(BaseRequest):
    """Request body for ``PATCH /prompts/{id}`` (catalog metadata only).

    Content is never editable here — it belongs to the draft, which has its own
    optimistic lock. Category and modalities are derived from the draft at save
    and from the version at publish, so they are not settable either.
    """

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    tags: list[str] | None = Field(default=None, max_length=20)


class DuplicatePromptRequest(BaseRequest):
    """Request body for ``POST /prompts/{id}/duplicate``."""

    name: str = Field(..., min_length=1, max_length=100)


class PublishVersionRequest(BaseRequest):
    """Request body for ``POST /prompts/{id}/versions``."""

    release_notes: str = Field(default="", max_length=2000)


class DeprecateVersionRequest(BaseRequest):
    """Request body for ``POST /prompts/{id}/versions/{v}/deprecate``."""

    message: str = Field(default="", max_length=2000)


class SetAliasRequest(BaseRequest):
    """Request body for ``PUT /prompts/{id}/aliases/{alias}``."""

    version: int = Field(..., ge=1)


class HistoryTurnRequest(BaseRequest):
    """One caller-supplied prior turn, folded in per the prompt's history policy.

    History belongs to the *caller*, not the prompt: an agent step or chat turn
    passes the conversation it already holds, and the prompt's ``history_policy``
    decides how much of it survives into the IR.
    """

    role: str = Field(default="user")
    text: str = Field(default="", max_length=100_000)


class ValidateBindingsRequest(BaseRequest):
    """Request body for ``POST /prompts/{ref}/bindings/validate``.

    ``slot_names`` are the keys of a consumer's ``slots`` map — names only. The
    values are runtime expressions the consumer resolves later, so this route
    checks the CONTRACT (declared vs. supplied names, required coverage) and hands
    back the declaration so an editor can build the binding form from it.
    """

    alias: str | None = Field(default=None, min_length=1, max_length=50)
    version: int | None = Field(default=None, ge=1)
    slot_names: list[str] = Field(default_factory=list, max_length=100)


class CompileRequest(BaseRequest):
    """Request body for ``POST /prompts/{id}/compile``.

    ``slots`` carries render-time values. Template variables are not accepted
    here: they are frozen into the published version, so accepting them at
    invocation would let a caller silently alter a published prompt's structure.
    """

    alias: str | None = Field(default=None, max_length=100)
    version: int | None = Field(default=None, ge=1)
    slots: dict[str, Any] = Field(default_factory=dict)
    history: list[HistoryTurnRequest] = Field(default_factory=list, max_length=200)


class DraftCompileRequest(BaseRequest):
    """Request body for ``POST /prompts/{id}/draft/compile``."""

    slots: dict[str, Any] = Field(default_factory=dict)
    history: list[HistoryTurnRequest] = Field(default_factory=list, max_length=200)


# ===========================================================================
# Response models
# ===========================================================================


class SchemaRefResponse(BaseResponse):
    block_id: str
    major: int


class EntityRefResponse(BaseResponse):
    name: str
    media_type: str = "image"
    media_url: str = ""
    description: str = ""


class SegmentResponse(BaseResponse):
    segment_id: str = ""
    role: str = "user"
    content_type: str = "text"
    template_body: str = ""
    order: int = 0
    conditional: str | None = None
    cacheable: bool = False
    schema_ref: SchemaRefResponse | None = None
    render_as: str | None = None
    entity_refs: list[EntityRefResponse] = Field(default_factory=list)
    media_url: str | None = None
    # Opaque author-authored JSON Schema — inner keys left untouched.
    json_schema: dict[str, Any] | None = None


class TemplateVariableResponse(BaseResponse):
    name: str
    substitute_into: str
    value: Any | None = None
    description: str = ""
    required: bool = True
    frozen: bool = True


class SlotResponse(BaseResponse):
    name: str
    type: str = "string"
    source_binding: str = "user_input"
    pii_policy: str = "allow"
    required: bool = False
    default: Any | None = None
    description: str = ""
    max_length: int | None = None
    max_tokens: int | None = None
    allowed_values: list[Any] | None = None
    min: float | None = None
    max: float | None = None
    min_items: int | None = None
    max_items: int | None = None


class SchemaBindingResponse(BaseResponse):
    namespace: str
    major: int | None = None
    block_id: str | None = None


class FieldGuidanceResponse(BaseResponse):
    description: str = ""
    values: dict[str, str] = Field(default_factory=dict)


class SegmentDefinitionResponse(BaseResponse):
    name: str
    prompt: str = ""
    fields: dict[str, Any] = Field(default_factory=dict)
    time_ranges: list[dict[str, Any]] = Field(default_factory=list)
    max_tokens: int | None = None
    schema_binding: SchemaBindingResponse | None = None
    field_guidance: dict[str, FieldGuidanceResponse | str] = Field(default_factory=dict)
    coverage: str = "sparse"


class OutputContractResponse(BaseResponse):
    schema_ref: SchemaRefResponse | None = None
    json_schema: dict[str, Any] | None = None
    enforcement_mode: str = "native_structured_output"
    on_unsupported: str = "reject_destination"
    pass_count: int = 1
    segment_definitions: list[SegmentDefinitionResponse] = Field(default_factory=list)
    time_source: str = "video_model"


class HistoryPolicyResponse(BaseResponse):
    kind: str = "none"
    window: int | None = None


class ToolBindingResponse(BaseResponse):
    name: str
    description: str = ""
    input_schema: dict[str, Any] | None = None
    schema_ref: SchemaRefResponse | None = None


class InvocationContextResponse(BaseResponse):
    invocation_mode: str = "single_shot"
    history_policy: HistoryPolicyResponse = Field(default_factory=HistoryPolicyResponse)
    tool_bindings: list[ToolBindingResponse] = Field(default_factory=list)
    guardrail_ref: str | None = None


class ModalityIoResponse(BaseResponse):
    input: list[str] = Field(default_factory=list)
    output: list[str] = Field(default_factory=list)


class CapabilityRequirementsResponse(BaseResponse):
    needs_roles: bool = False
    needs_tool_use: bool = False
    needs_multimodal: bool = False
    needs_streaming: bool = False
    needs_json_output: bool = False
    needs_time_based_segmentation: bool = False
    needs_entity_anchor: bool = False


class _ContentResponse(BaseResponse):
    category: str = "chat"
    modality_io: ModalityIoResponse = Field(default_factory=ModalityIoResponse)
    capability_requirements: CapabilityRequirementsResponse = Field(
        default_factory=CapabilityRequirementsResponse
    )
    segments: list[SegmentResponse] = Field(default_factory=list)
    template_variables: list[TemplateVariableResponse] = Field(default_factory=list)
    slots: list[SlotResponse] = Field(default_factory=list)
    output_contract: OutputContractResponse | None = None
    invocation_context: InvocationContextResponse = Field(default_factory=InvocationContextResponse)
    metadata: dict[str, Any] = Field(default_factory=dict)


class DraftResponse(_ContentResponse):
    prompt_id: str
    base_version: int | None = None
    updated_at: str = ""
    updated_by: str = ""

    @classmethod
    def from_domain(cls, draft: Any) -> DraftResponse:
        return cls.model_validate(draft, from_attributes=True)


class VersionResponse(_ContentResponse):
    prompt_id: str
    version: int
    #: Display name and slug as they were when this version was published.
    name: str = ""
    slug: str = ""
    status: str
    # The same digest PromptVersionPublished carries.
    content_digest: str = ""
    release_notes: str = ""
    deprecation_message: str | None = None
    released_at: str = ""
    published_by: str = ""
    created_at: str = ""
    created_by: str = ""

    @classmethod
    def from_domain(cls, version: Any) -> VersionResponse:
        from domain.services import content_digest

        response = cls.model_validate(version, from_attributes=True)
        return response.model_copy(update={"content_digest": content_digest(version)})


class PromptResponse(BaseResponse):
    prompt_id: str
    name: str
    slug: str = ""
    description: str = ""
    category: str = "chat"
    tags: list[str] = Field(default_factory=list)
    modality_io: ModalityIoResponse = Field(default_factory=ModalityIoResponse)
    capability_requirements: CapabilityRequirementsResponse = Field(
        default_factory=CapabilityRequirementsResponse
    )
    latest_published_version: int | None = None
    aliases: dict[str, int] = Field(default_factory=dict)
    status: str = "draft"
    owner: str = ""
    team_id: str | None = None
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    updated_by: str = ""
    scheduled_purge_at: str | None = None
    name_revision: int = 1
    previous_names: list[str] = Field(default_factory=list)

    @classmethod
    def from_domain(cls, meta: Any) -> PromptResponse:
        return cls.model_validate(meta, from_attributes=True)


class PromptSummary(BaseResponse):
    """Abbreviated list item for ``GET /prompts``."""

    prompt_id: str
    name: str
    slug: str = ""
    category: str = "chat"
    tags: list[str] = Field(default_factory=list)
    modality_io: ModalityIoResponse = Field(default_factory=ModalityIoResponse)
    capability_requirements: CapabilityRequirementsResponse = Field(
        default_factory=CapabilityRequirementsResponse
    )
    latest_published_version: int | None = None
    aliases: dict[str, int] = Field(default_factory=dict)
    status: str = "draft"
    owner: str = ""
    team_id: str | None = None
    updated_at: str = ""

    @classmethod
    def from_domain(cls, meta: Any) -> PromptSummary:
        return cls.model_validate(meta, from_attributes=True)


class AliasResponse(BaseResponse):
    prompt_id: str
    alias: str
    version: int | None = None
    previous_version: int | None = None
    updated_at: str = ""


class ValidationIssueResponse(BaseResponse):
    code: str
    message: str
    field: str | None = None
    segment_id: str | None = None
    line: int | None = None
    column: int | None = None


class DraftValidationResponse(BaseResponse):
    valid: bool = True
    errors: list[ValidationIssueResponse] = Field(default_factory=list)
    warnings: list[ValidationIssueResponse] = Field(default_factory=list)

    @classmethod
    def from_domain(cls, validation: Any) -> DraftValidationResponse:
        return cls.model_validate(validation, from_attributes=True)


class DraftSaveResponse(BaseResponse):
    """``PUT /prompts/{id}/draft`` — the saved draft plus its validation report."""

    draft: DraftResponse
    validation: DraftValidationResponse


# ---------------------------------------------------------------------------
# Compile response — the IR contract with the Models Service
# ---------------------------------------------------------------------------


class IrPartResponse(BaseResponse):
    """One provider-agnostic content part.

    No provider field names appear here by design: the Models Service translates
    these into Bedrock/Fireworks/fal/Pegasus wire shapes. If this ever grows a
    ``source.bytes`` or an ``image_url``, the boundary has leaked.
    """

    type: str = "text"
    text: str | None = None
    media_url: str | None = None
    media_type: str | None = None
    entity_name: str | None = None
    json_schema: dict[str, Any] | None = None
    cacheable: bool = False


class IrMessageResponse(BaseResponse):
    role: str = "user"
    parts: list[IrPartResponse] = Field(default_factory=list)


class IrResponse(BaseResponse):
    messages: list[IrMessageResponse] = Field(default_factory=list)
    entity_anchors: list[EntityRefResponse] = Field(default_factory=list)
    estimated_tokens: int = 0


class ToolDefinitionResponse(BaseResponse):
    name: str
    description: str = ""
    # Opaque JSON Schema — property names are the tool author's.
    input_schema: dict[str, Any] = Field(default_factory=dict)


class AwaitingBindingResponse(BaseResponse):
    """One unresolved binding the caller must supply before invocation."""

    binding_type: str = ""
    placeholder: str = ""
    substitute_into: str | None = None
    required: bool = True
    description: str = ""


class BindingValidationResponse(BaseResponse):
    """Response body for ``POST /prompts/{ref}/bindings/validate``."""

    prompt_id: str
    slug: str = ""
    version: int | None = None
    alias: str | None = None
    resolved_against: str = "version"
    valid: bool = True
    slots: list[SlotResponse] = Field(default_factory=list)
    unknown_slots: list[str] = Field(default_factory=list)
    missing_required_slots: list[str] = Field(default_factory=list)
    modality_io: ModalityIoResponse = Field(default_factory=ModalityIoResponse)
    capability_requirements: CapabilityRequirementsResponse = Field(
        default_factory=CapabilityRequirementsResponse
    )
    output_contract: OutputContractResponse | None = None

    @classmethod
    def from_domain(cls, result: Any) -> BindingValidationResponse:
        return cls.model_validate({**result.model_dump(mode="json"), "valid": result.valid})


class CompileResponse(BaseResponse):
    """What ``/compile`` returns: the IR plus everything needed to gate it.

    The Models Service reads this and nothing else about the prompt. It selects a
    destination, applies the capability/integration/cost gates against its own
    catalog, translates the IR to wire format, and normalizes the response.
    """

    prompt_id: str
    version: int = 0
    alias: str | None = None
    name: str = ""
    slug: str = ""
    category: str = "chat"
    modality_io: ModalityIoResponse = Field(default_factory=ModalityIoResponse)
    capability_requirements: CapabilityRequirementsResponse = Field(
        default_factory=CapabilityRequirementsResponse
    )
    ir: IrResponse = Field(default_factory=IrResponse)
    tool_definitions: list[ToolDefinitionResponse] = Field(default_factory=list)
    output_contract: OutputContractResponse | None = None
    # Compiled Draft 2020-12 schema the response must conform to — verbatim.
    resolved_output_schema: dict[str, Any] | None = None
    awaiting_bindings: list[AwaitingBindingResponse] = Field(default_factory=list)
    invocation_context: InvocationContextResponse = Field(default_factory=InvocationContextResponse)
    redacted_slots: list[str] = Field(default_factory=list)

    @classmethod
    def from_domain(cls, result: Any) -> CompileResponse:
        return cls.model_validate(result, from_attributes=True)


# ---------------------------------------------------------------------------
# Usage
# ---------------------------------------------------------------------------


class _UsageSummary(BaseResponse):
    total_executions: int = 0
    successful_executions: int = 0
    failed_executions: int = 0
    total_tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    avg_latency_ms: int = 0


class _UsageBucket(BaseResponse):
    """Per-version / per-source counts. Keys stay verbatim (version numbers, source names)."""

    executions: int = 0


class _DailyTrendPoint(BaseResponse):
    date: str = ""
    executions: int = 0
    total_tokens: int = 0


class UsageResponse(BaseResponse):
    prompt_id: str
    period: str
    summary: _UsageSummary = Field(default_factory=_UsageSummary)
    by_version: dict[str, _UsageBucket] = Field(default_factory=dict)
    by_source: dict[str, _UsageBucket] = Field(default_factory=dict)
    # Typed rather than ``dict[str, Any]``: a raw dict would keep its snake_case
    # keys through ``json_response`` (which skips conversion for models).
    daily_trend: list[_DailyTrendPoint] = Field(default_factory=list)

    @classmethod
    def from_result(cls, result: dict[str, Any]) -> UsageResponse:
        return cls.model_validate(result)
