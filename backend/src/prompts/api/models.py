"""Pydantic request/response models for the Prompt Service v3 API.

Request models extend ``BaseRequest`` (camelCase aliases, ``extra="forbid"``).
Response models extend ``BaseResponse`` (camelCase aliases on declared fields).

Explicit models are used — rather than ``json_response(dict)`` auto case
conversion — because a prompt embeds user-authored JSON Schemas (``schema``,
``fields``, the resolved output schema) whose property names must **not** be
camelCased. ``BaseRequest``/``BaseResponse`` translate declared field names and
leave ``dict``-typed field *values* untouched.

The request tree mirrors ``domain.models`` one-for-one, so ``model_dump()`` hands
the domain a payload it can validate directly.

"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, model_validator

from shared_utilities.models import BaseRequest, BaseResponse

# ===========================================================================
# Content (request side)
# ===========================================================================


class MediaCountRequest(BaseRequest):
    min: int = Field(default=1, ge=0)
    max: int = Field(default=1, ge=1, le=100)


class VariableRequest(BaseRequest):
    name: str = Field(..., min_length=1, max_length=64)
    type: str = Field(default="text")
    required: bool = True
    description: str = Field(default="", max_length=2000)
    default: Any | None = None
    allowed_values: list[Any] | None = Field(default=None, max_length=200)
    min: float | None = None
    max: float | None = None
    max_length: int | None = Field(default=None, ge=1)
    purpose: str | None = None
    control_type: str | None = None
    count: MediaCountRequest | None = None
    strength: float | None = Field(default=None, ge=0, le=1)
    accepts: Literal["proxy", "original"] | None = None
    window: int | None = Field(default=None, ge=0)


class SchemaRefRequest(BaseRequest):
    block_id: str = Field(..., min_length=1)
    major: int = Field(..., ge=1)


class OutputRequest(BaseRequest):
    """``schema`` is an inline JSON Schema; ``block`` a Schema Service block major."""

    schema_: dict[str, Any] | None = Field(default=None, alias="schema")
    block: SchemaRefRequest | None = None
    strict: bool = False

    def to_domain(self) -> dict[str, Any]:
        return {
            "json_schema": self.schema_,
            "schema_ref": self.block.model_dump() if self.block else None,
            "strict": self.strict,
        }


class VoiceSettingsRequest(BaseRequest):
    stability: float | None = None
    similarity: float | None = None
    style: float | None = None
    speed: float | None = None


class SettingsRequest(BaseRequest):
    temperature: float | None = None
    max_tokens: int | None = Field(default=None, ge=1)
    reasoning_effort: str | None = None
    negative_prompt: str | None = Field(default=None, max_length=4000)
    aspect_ratio: str | None = None
    resolution: str | None = None
    duration: float | None = None
    count: int | None = Field(default=None, ge=1)
    seed: int | None = None
    guidance: float | None = None
    generate_audio: bool | None = None
    enhance_prompt: bool | None = None
    language: str | None = None
    output_format: str | None = None
    voice_settings: VoiceSettingsRequest | None = None


class ModelRefRequest(BaseRequest):
    """A model reference, in the platform's three ``model_reference`` shapes or ours.

    Shipped nodes carry a plain string (an alias id, or ``provider/model``),
    ``{kind: "alias", aliasId}`` or ``{kind: "providerModel", providerId,
    providerModelId, region?}``. All are normalised to ``alias`` or
    ``provider_id`` + ``model_id`` (+ ``region``), so stored bindings and
    ``followers_of_alias`` see one shape.
    """

    alias: str | None = None
    model_id: str | None = None
    provider_id: str | None = None
    region: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalise(cls, data: Any) -> Any:
        if isinstance(data, str):
            ref = data.strip()
            provider, sep, model = ref.partition("/")
            if sep and provider and model:
                return {"provider_id": provider, "model_id": model}
            return {"alias": ref}
        if not isinstance(data, dict):
            return data
        out = dict(data)
        out.pop("kind", None)
        if "aliasId" in out:
            out["alias"] = out.pop("aliasId")
        if "providerModelId" in out:
            out["model_id"] = out.pop("providerModelId")
        return out


class RecommendedRequest(BaseRequest):
    model: ModelRefRequest | None = None
    settings: SettingsRequest = Field(default_factory=SettingsRequest)


class SegmentDurationRequest(BaseRequest):
    min: float | None = Field(default=None, ge=0)
    max: float | None = Field(default=None, ge=0)


class SchemaBindingRequest(BaseRequest):
    namespace: str = Field(..., min_length=1)
    major: int | None = Field(default=None, ge=1)
    block_id: str | None = None


class FieldGuidanceRequest(BaseRequest):
    description: str = Field(default="", max_length=2000)
    values: dict[str, str] = Field(default_factory=dict)


class FieldRequest(BaseRequest):
    name: str = Field(..., min_length=1, max_length=64)
    type: str = Field(default="string")
    description: str = Field(default="", max_length=2000)
    enum: list[Any] | None = None
    items: dict[str, Any] | None = None


class DefinitionRequest(BaseRequest):
    id: str = Field(..., min_length=1, max_length=64)
    description: str = Field(default="", max_length=8000)
    coverage: Literal["sparse", "partition"] = "sparse"
    time_ranges: list[dict[str, Any]] = Field(default_factory=list)
    reference_images: list[str] = Field(default_factory=list, max_length=4)
    fields: list[FieldRequest] = Field(default_factory=list, max_length=20)
    schema_binding: SchemaBindingRequest | None = None
    field_guidance: dict[str, FieldGuidanceRequest | str] = Field(default_factory=dict)

    def to_domain(self) -> dict[str, Any]:
        out = self.model_dump(exclude={"fields"})
        out["fields"] = [f.model_dump(exclude_none=True) for f in self.fields]
        return out


class ContentRequest(BaseRequest):
    """The editable content of a prompt (draft, create, import, inline).

    A full replace: ``PUT /draft`` sends the whole content. ``prompt_type`` is fixed at
    creation; the draft route overrides whatever is sent with the prompt's own.
    """

    prompt_type: Literal["standard", "segmentation"] = "standard"
    variables: list[VariableRequest] = Field(default_factory=list, max_length=50)
    cache: Literal["auto", "off"] = "auto"
    recommended: RecommendedRequest | None = None
    body: str = Field(default="", max_length=300 * 1024)
    produces: Literal["text", "json", "image", "video", "audio"] = "text"
    output: OutputRequest | None = None
    #: Reserved; the domain rejects a non-null value.
    variants: Any | None = None
    time_source: Literal["video_model", "transcript_cues"] = "video_model"
    instructions: str | None = Field(default=None, max_length=300 * 1024)
    segment_duration: SegmentDurationRequest | None = None
    definitions: list[DefinitionRequest] = Field(default_factory=list, max_length=10)

    def to_domain(self) -> dict[str, Any]:
        out = self.model_dump(exclude={"output", "definitions"}, exclude_unset=True)
        if "output" in self.model_fields_set:
            out["output"] = self.output.to_domain() if self.output else None
        if "definitions" in self.model_fields_set:
            out["definitions"] = [d.to_domain() for d in self.definitions]
        return out


class CreatePromptRequest(BaseRequest):
    """``POST /prompts``. ``slug`` is optional; authored, it is taken verbatim."""

    name: str = Field(..., min_length=1, max_length=100)
    slug: str | None = Field(
        default=None,
        min_length=1,
        max_length=60,
        pattern=r"^[a-z0-9](?:-?[a-z0-9]){0,59}$",
    )
    description: str = Field(default="", max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    team_id: str | None = None
    prompt_type: Literal["standard", "segmentation"] = "standard"
    draft: ContentRequest | None = None
    #: Set by the Templates destination only.
    source_template_id: str | None = None
    source_template_version: str | None = None


class UpdatePromptRequest(BaseRequest):
    """``PATCH /prompts/{id}`` — catalog metadata only."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    tags: list[str] | None = Field(default=None, max_length=20)


class DuplicatePromptRequest(BaseRequest):
    name: str = Field(..., min_length=1, max_length=100)
    version: str | None = None


class PublishVersionRequest(BaseRequest):
    """``POST /prompts/{id}/versions``.

    ``bump`` may raise the computed bump; a smaller one is a 422. ``version`` is the
    import-only override the Templates destination sends.
    """

    release_notes: str = Field(default="", max_length=2000)
    bump: Literal["major", "minor", "patch"] | None = None
    move_labels: list[str] = Field(default_factory=list, max_length=10)
    version: str | None = Field(default=None, pattern=r"^\d+\.\d+\.\d+$")
    source_template_version: str | None = None


class SetLabelRequest(BaseRequest):
    """``PUT /prompts/{id}/labels/{label}``. ``confirm`` acknowledges bindings on the label."""

    version: str = Field(..., pattern=r"^\d+\.\d+\.\d+$")
    confirm: bool = False


class _Reference(BaseRequest):
    """One of ``version`` | ``label`` | ``range``; none means the newest major."""

    version: str | None = Field(default=None, pattern=r"^\d+\.\d+\.\d+$")
    label: str | None = Field(default=None, min_length=1, max_length=32)
    range: str | None = Field(default=None, pattern=r"^\^\d+(\.\d+){0,2}$")

    @model_validator(mode="after")
    def _one_reference(self) -> _Reference:
        if sum(x is not None for x in (self.version, self.label, self.range)) > 1:
            raise ValueError("give at most one of version, label or range")
        return self


class BindingContextRequest(BaseRequest):
    """Who is binding: written as a ``BINDING#`` row when present."""

    pipeline_id: str = Field(..., min_length=1)
    node_id: str = Field(..., min_length=1)
    pipeline_name: str = ""
    prompt_ref: str = ""


class ValidateBindingsRequest(_Reference):
    """``POST /prompts/{ref}/bindings/validate`` — names only, no render."""

    variable_names: list[str] = Field(default_factory=list, max_length=100)
    model: ModelRefRequest | None = None
    binding: BindingContextRequest | None = None


class RemoveBindingsRequest(BaseRequest):
    """``POST /prompts/{ref}/bindings/remove`` — a pipeline delete was accepted."""

    pipeline_id: str = Field(..., min_length=1)


class CompileRequest(_Reference):
    """``POST /prompts/{ref}/compile``.

    ``variables`` carries the values; ``draft: true`` compiles the draft (edit
    permission is checked); ``inline`` compiles content a node carries.
    """

    draft: bool = False
    inline: ContentRequest | None = None
    variables: dict[str, Any] = Field(default_factory=dict)


class DraftCompileRequest(BaseRequest):
    variables: dict[str, Any] = Field(default_factory=dict)


class RecordExecutionRequest(BaseRequest):
    """``POST /prompts/{ref}/executions`` — an **Apply** by chat or an agent."""

    source: Literal["chat", "agent"]
    version: str = Field(..., pattern=r"^\d+\.\d+\.\d+$")
    model_id: str | None = None
    provider_id: str | None = None
    invocation_id: str | None = None
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    latency_ms: int = Field(default=0, ge=0)
    status: Literal["success", "failed"] = "success"
    variables: dict[str, Any] = Field(default_factory=dict)
    compiled_prompt: dict[str, Any] | None = None
    content_digest: str = ""
    agent_id: str | None = None
    conversation_id: str | None = None


# ===========================================================================
# Response models
# ===========================================================================


class MediaCountResponse(BaseResponse):
    min: int = 1
    max: int = 1


class VariableResponse(BaseResponse):
    name: str
    type: str = "text"
    required: bool = True
    description: str = ""
    default: Any | None = None
    allowed_values: list[Any] | None = None
    min: float | None = None
    max: float | None = None
    max_length: int | None = None
    purpose: str | None = None
    control_type: str | None = None
    count: MediaCountResponse | None = None
    strength: float | None = None
    accepts: str | None = None
    window: int | None = None


class SchemaRefResponse(BaseResponse):
    block_id: str
    major: int


class OutputResponse(BaseResponse):
    schema_: dict[str, Any] | None = Field(default=None, alias="schema")
    block: SchemaRefResponse | None = None
    strict: bool = False

    @classmethod
    def from_domain(cls, output: Any) -> OutputResponse | None:
        if output is None:
            return None
        return cls(
            schema=output.json_schema,
            block=SchemaRefResponse.model_validate(output.schema_ref, from_attributes=True)
            if output.schema_ref
            else None,
            strict=output.strict,
        )


class VoiceSettingsResponse(BaseResponse):
    stability: float | None = None
    similarity: float | None = None
    style: float | None = None
    speed: float | None = None


class SettingsResponse(BaseResponse):
    temperature: float | None = None
    max_tokens: int | None = None
    reasoning_effort: str | None = None
    negative_prompt: str | None = None
    aspect_ratio: str | None = None
    resolution: str | None = None
    duration: float | None = None
    count: int | None = None
    seed: int | None = None
    guidance: float | None = None
    generate_audio: bool | None = None
    enhance_prompt: bool | None = None
    language: str | None = None
    output_format: str | None = None
    voice_settings: VoiceSettingsResponse | None = None


class ModelRefResponse(BaseResponse):
    alias: str | None = None
    model_id: str | None = None
    provider_id: str | None = None


class RecommendedResponse(BaseResponse):
    model: ModelRefResponse | None = None
    settings: SettingsResponse = Field(default_factory=SettingsResponse)


class SegmentDurationResponse(BaseResponse):
    min: float | None = None
    max: float | None = None


class SchemaBindingResponse(BaseResponse):
    namespace: str
    major: int | None = None
    block_id: str | None = None


class FieldGuidanceResponse(BaseResponse):
    description: str = ""
    values: dict[str, str] = Field(default_factory=dict)


class FieldResponse(BaseResponse):
    name: str
    type: str = "string"
    description: str = ""
    enum: list[Any] | None = None
    items: dict[str, Any] | None = None


class DefinitionResponse(BaseResponse):
    id: str
    description: str = ""
    coverage: str = "sparse"
    time_ranges: list[dict[str, Any]] = Field(default_factory=list)
    reference_images: list[str] = Field(default_factory=list)
    fields: list[FieldResponse] = Field(default_factory=list)
    schema_binding: SchemaBindingResponse | None = None
    field_guidance: dict[str, FieldGuidanceResponse] = Field(default_factory=dict)

    @classmethod
    def from_domain(cls, definition: Any) -> DefinitionResponse:
        guidance = {
            name: FieldGuidanceResponse(description=g)
            if isinstance(g, str)
            else FieldGuidanceResponse.model_validate(g, from_attributes=True)
            for name, g in definition.field_guidance.items()
        }
        return cls(
            id=definition.id,
            description=definition.description,
            coverage=definition.coverage.value,
            time_ranges=list(definition.time_ranges),
            reference_images=list(definition.reference_images),
            fields=[FieldResponse.model_validate(f) for f in definition.field_list()],
            schema_binding=SchemaBindingResponse.model_validate(
                definition.schema_binding, from_attributes=True
            )
            if definition.schema_binding
            else None,
            field_guidance=guidance,
        )


class _ContentResponse(BaseResponse):
    prompt_type: str = "standard"
    variables: list[VariableResponse] = Field(default_factory=list)
    cache: str = "auto"
    recommended: RecommendedResponse | None = None
    body: str = ""
    produces: str = "text"
    output: OutputResponse | None = None
    time_source: str = "video_model"
    instructions: str | None = None
    segment_duration: SegmentDurationResponse | None = None
    definitions: list[DefinitionResponse] = Field(default_factory=list)

    @classmethod
    def _content_fields(cls, content: Any) -> dict[str, Any]:
        return {
            "prompt_type": content.prompt_type.value,
            "variables": [
                VariableResponse.model_validate(v, from_attributes=True) for v in content.variables
            ],
            "cache": content.cache.value,
            "recommended": RecommendedResponse.model_validate(
                content.recommended, from_attributes=True
            )
            if content.recommended
            else None,
            "body": content.body,
            "produces": content.produces.value,
            "output": OutputResponse.from_domain(content.output),
            "time_source": content.time_source.value,
            "instructions": content.instructions,
            "segment_duration": SegmentDurationResponse.model_validate(
                content.segment_duration, from_attributes=True
            )
            if content.segment_duration
            else None,
            "definitions": [DefinitionResponse.from_domain(d) for d in content.definitions],
        }


class DraftResponse(_ContentResponse):
    prompt_id: str
    base_version: str | None = None
    updated_at: str = ""
    updated_by: str = ""

    @classmethod
    def from_domain(cls, draft: Any) -> DraftResponse:
        return cls(
            prompt_id=draft.prompt_id,
            base_version=draft.base_version,
            updated_at=draft.updated_at,
            updated_by=draft.updated_by,
            **cls._content_fields(draft),
        )


class VersionResponse(_ContentResponse):
    prompt_id: str
    version: str
    bump: str = "major"
    name: str = ""
    slug: str = ""
    release_notes: str = ""
    published_at: str = ""
    published_by: str = ""
    content_digest: str = ""
    signature_digest: str = ""
    source_template_version: str | None = None

    @classmethod
    def from_domain(cls, version: Any) -> VersionResponse:
        return cls(
            prompt_id=version.prompt_id,
            version=version.version,
            bump=version.bump.value,
            name=version.name,
            slug=version.slug,
            release_notes=version.release_notes,
            published_at=version.published_at,
            published_by=version.published_by,
            content_digest=version.content_digest,
            signature_digest=version.signature_digest,
            source_template_version=version.source_template_version,
            **cls._content_fields(version),
        )


class NeedsResponse(BaseResponse):
    input_modalities: list[str] = Field(default_factory=list)
    media_by_purpose: dict[str, int] = Field(default_factory=dict)
    inline_references: bool = False
    json_output: bool = False
    roles: bool = False
    segmentation: bool = False
    pass_count: int = 0
    library_kinds: list[str] = Field(default_factory=list)


class DerivedResponse(BaseResponse):
    input_modalities: list[str] = Field(default_factory=list)
    produces: str = "text"
    needs: NeedsResponse = Field(default_factory=NeedsResponse)


class PromptResponse(BaseResponse):
    prompt_id: str
    name: str
    slug: str = ""
    description: str = ""
    prompt_type: str = "standard"
    tags: list[str] = Field(default_factory=list)
    derived: DerivedResponse = Field(default_factory=DerivedResponse)
    latest_version: str | None = None
    latest_by_major: dict[str, str] = Field(default_factory=dict)
    labels: dict[str, str] = Field(default_factory=dict)
    status: str = "active"
    archived: bool = False
    owner: str = ""
    team_id: str | None = None
    source_template_id: str | None = None
    source_template_version: str | None = None
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    updated_by: str = ""
    scheduled_purge_at: str | None = None
    name_revision: int = 1
    previous_names: list[str] = Field(default_factory=list)

    @classmethod
    def from_domain(cls, meta: Any) -> PromptResponse:
        return cls.model_validate({**meta.model_dump(mode="json"), "archived": meta.archived})


class PromptSummary(BaseResponse):
    """Abbreviated list item for ``GET /prompts``."""

    prompt_id: str
    name: str
    slug: str = ""
    description: str = ""
    prompt_type: str = "standard"
    tags: list[str] = Field(default_factory=list)
    derived: DerivedResponse = Field(default_factory=DerivedResponse)
    latest_version: str | None = None
    labels: dict[str, str] = Field(default_factory=dict)
    status: str = "active"
    archived: bool = False
    owner: str = ""
    team_id: str | None = None
    updated_at: str = ""

    @classmethod
    def from_domain(cls, meta: Any) -> PromptSummary:
        return cls.model_validate({**meta.model_dump(mode="json"), "archived": meta.archived})


class LabelsResponse(BaseResponse):
    prompt_id: str
    labels: dict[str, str] = Field(default_factory=dict)


class BindingResponse(BaseResponse):
    prompt_id: str
    pipeline_id: str
    node_id: str
    pipeline_name: str = ""
    prompt_ref: str = ""
    range: str | None = None
    label: str | None = None
    version: str | None = None
    model: dict[str, Any] | None = None
    updated_at: str = ""


class ChangeResponse(BaseResponse):
    bump: str
    message: str
    field: str = ""


class PublishPreviewResponse(BaseResponse):
    """``POST /prompts/{id}/versions/preview``."""

    bump: str
    next_version: str
    changes: list[ChangeResponse] = Field(default_factory=list)
    bindings_on_older_majors: list[BindingResponse] = Field(default_factory=list)
    labels: dict[str, str] = Field(default_factory=dict)


class ValidationIssueResponse(BaseResponse):
    code: str
    message: str
    field: str | None = None
    definition_id: str | None = None
    line: int | None = None
    column: int | None = None


class DetectedVariableResponse(BaseResponse):
    name: str
    usages: list[str] = Field(default_factory=list)
    nested: dict[str, list[str]] = Field(default_factory=dict)
    declared: bool = False


class DraftValidationResponse(BaseResponse):
    valid: bool = True
    errors: list[ValidationIssueResponse] = Field(default_factory=list)
    warnings: list[ValidationIssueResponse] = Field(default_factory=list)
    detected_variables: list[DetectedVariableResponse] = Field(default_factory=list)

    @classmethod
    def from_domain(cls, validation: Any) -> DraftValidationResponse:
        return cls.model_validate(validation, from_attributes=True)


class DraftSaveResponse(BaseResponse):
    draft: DraftResponse
    validation: DraftValidationResponse


# ---------------------------------------------------------------------------
# Compile response — the IR contract with the Models Service
# ---------------------------------------------------------------------------


class AssetRefResponse(BaseResponse):
    kind: str = "asset"
    asset_id: str | None = None
    accepts: str | None = None
    url: str | None = None


class LibraryRefResponse(BaseResponse):
    collection_id: str
    kind: str


class IrPartResponse(BaseResponse):
    """One provider-agnostic content part. No provider field names, by design."""

    type: str = "text"
    text: str | None = None
    cache_boundary: bool | None = None
    name: str | None = None
    purpose: str | None = None
    control_type: str | None = None
    strength: float | None = None
    ref: AssetRefResponse | None = None
    library: LibraryRefResponse | None = None
    resource_id: str | None = None


class IrMessageResponse(BaseResponse):
    role: str = "user"
    parts: list[IrPartResponse] = Field(default_factory=list)


class IrResponse(BaseResponse):
    messages: list[IrMessageResponse] = Field(default_factory=list)


class SegmentationBlockResponse(BaseResponse):
    time_source: str = "video_model"
    segment_duration: SegmentDurationResponse | None = None
    definitions: list[DefinitionResponse] = Field(default_factory=list)


class ResolvedOutputResponse(BaseResponse):
    # Compiled Draft 2020-12 schema the response must conform to — verbatim.
    resolved_schema: dict[str, Any] | None = None
    strict: bool = False


class ResolveReferenceResponse(BaseResponse):
    """``GET /prompts/{ref}/resolve`` — the exact version a reference names."""

    prompt_id: str
    slug: str = ""
    version: str
    content_digest: str = ""
    resolved_against: str = "latest"


class CompileResponse(BaseResponse):
    """What ``/compile`` returns: the IR plus everything needed to fit and gate it."""

    prompt_id: str
    version: str | None = None
    draft: bool = False
    label: str | None = None
    range: str | None = None
    name: str = ""
    slug: str = ""
    prompt_type: str = "standard"
    produces: str = "text"
    ir: IrResponse = Field(default_factory=IrResponse)
    segmentation: SegmentationBlockResponse | None = None
    output: ResolvedOutputResponse | None = None
    settings: SettingsResponse = Field(default_factory=SettingsResponse)
    recommended_model: ModelRefResponse | None = None
    needs: NeedsResponse = Field(default_factory=NeedsResponse)
    estimated_tokens: int = 0
    content_digest: str = ""
    warnings: list[ValidationIssueResponse] = Field(default_factory=list)

    @classmethod
    def from_domain(cls, result: Any) -> CompileResponse:
        payload = result.model_dump(mode="json")
        if result.segmentation is not None:
            payload["segmentation"] = {
                "time_source": result.segmentation.time_source.value,
                "segment_duration": payload["segmentation"].get("segment_duration"),
                "definitions": [
                    DefinitionResponse.from_domain(d) for d in result.segmentation.definitions
                ],
            }
        return cls.model_validate(payload)


class BindingValidationResponse(BaseResponse):
    """``POST /prompts/{ref}/bindings/validate``."""

    prompt_id: str
    slug: str = ""
    version: str | None = None
    label: str | None = None
    range: str | None = None
    resolved_against: str = "version"
    valid: bool = True
    prompt_type: str = "standard"
    produces: str = "text"
    variables: list[VariableResponse] = Field(default_factory=list)
    unknown_variables: list[str] = Field(default_factory=list)
    missing_required_variables: list[str] = Field(default_factory=list)
    needs: NeedsResponse = Field(default_factory=NeedsResponse)
    recommended: RecommendedResponse | None = None
    output: OutputResponse | None = None
    update_available: bool = False

    @classmethod
    def from_domain(cls, result: Any) -> BindingValidationResponse:
        payload = {**result.model_dump(mode="json"), "valid": result.valid}
        payload["output"] = OutputResponse.from_domain(result.output)
        return cls.model_validate(payload)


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
    daily_trend: list[_DailyTrendPoint] = Field(default_factory=list)

    @classmethod
    def from_result(cls, result: dict[str, Any]) -> UsageResponse:
        return cls.model_validate(result)
