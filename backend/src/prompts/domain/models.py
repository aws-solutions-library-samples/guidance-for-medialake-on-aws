"""Prompt Service v2 domain models — pure Python, no AWS imports.

The Prompt Service owns provider-agnostic template storage, validation, and
rendering into an **intermediate representation (IR)**. It never imports a
provider SDK and never emits a provider field name. Destination selection,
IR-to-wire translation, transport, and response normalization all belong to the
Models Service.

Storage/domain entities inherit ``InternalModel`` (snake_case, ``extra="ignore"``)
so they hydrate directly from DynamoDB items via ``model_validate(item)`` and
silently drop structural keys (``PK``/``SK``/``GSI*``). The API boundary
converts to camelCase on the wire — domain and infra code never see camelCase.

Two non-overlapping variable systems:

* **Template variables** are import-time structural substitutions. They carry a
  ``substitute_into`` pointer naming the structural field they replace, and are
  frozen once the prompt is published — they are part of the template's shape.
* **Slots** are render-time value injections. They declare where a value comes
  from (``source_binding``), a PII policy, and length bounds. They never alter
  the template's structure.

A ``substitute_into`` that targets a slot-bearing field is a validation error:
the two systems must not overlap.

"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, model_serializer, model_validator

from shared_utilities.models import InternalModel

# ---------------------------------------------------------------------------
# Catalog / lifecycle enums
# ---------------------------------------------------------------------------


class PromptStatus(StrEnum):
    """Lifecycle status of a prompt.

    ``draft`` — never published; ``active`` — has a published version and is the
    supported choice; ``deprecated`` — still resolvable but discouraged;
    ``archived`` — soft-deleted, not resolvable.
    """

    DRAFT = "draft"
    ACTIVE = "active"
    DEPRECATED = "deprecated"
    ARCHIVED = "archived"


class VersionStatus(StrEnum):
    """Status of a published prompt version."""

    PUBLISHED = "published"
    DEPRECATED = "deprecated"


class PromptCategory(StrEnum):
    """What kind of work the prompt does.

    This is the *prompt* axis. It must never leak into the catalog's closed
    ``kind`` facet (``prompt|pipeline|schema|skill|agent``). The
    catalog kind of every prompt is always ``prompt``.
    """

    CHAT = "chat"
    COMPLETION = "completion"
    VISION = "vision"
    IMAGE_GEN = "image_gen"
    VIDEO_GEN = "video_gen"
    AUDIO = "audio"
    EMBEDDING = "embedding"
    TOOL = "tool"
    VIDEO_ANALYSIS = "video_analysis"


class InputModality(StrEnum):
    """A modality the prompt consumes."""

    TEXT = "text"
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"
    FILE = "file"


class OutputModality(StrEnum):
    """A modality the prompt produces."""

    TEXT = "text"
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"
    JSON = "json"
    TIMECODED_SEGMENTS = "timecoded_segments"


# ---------------------------------------------------------------------------
# Segment enums
# ---------------------------------------------------------------------------


class SegmentRole(StrEnum):
    """Conversational role of a segment.

    ``none`` is first-class, not a fallback: destinations such as fal.ai and
    TwelveLabs Pegasus have no role concept at all. A prompt authored for those
    destinations declares ``none`` rather than pretending to be a chat turn.
    """

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"
    NONE = "none"


class SegmentContentType(StrEnum):
    """What a segment's body carries."""

    TEXT = "text"
    IMAGE_REF = "image_ref"
    VIDEO_REF = "video_ref"
    AUDIO_REF = "audio_ref"
    FILE_REF = "file_ref"
    JSON_SCHEMA = "json_schema"
    SCHEMA_REF = "schema_ref"
    ENTITY_REF = "entity_ref"
    #: Renders the prompt's OWN ``output_contract`` into the prompt as text, via
    #: ``render_as`` (verbatim schema, natural-language summary, or an example
    #: instance). The shape is then authored once — on the contract the Models
    #: Service enforces — and the instruction the model reads is derived from it,
    #: instead of a hand-written JSON block in prose that drifts from the contract.
    OUTPUT_CONTRACT = "output_contract"


class SchemaRenderAs(StrEnum):
    """How a ``schema_ref`` segment is rendered *into* the prompt.

    This is the reference-in-prompt mechanism, distinct from output conformance:
    the schema becomes prompt text the model reads, not a contract the response
    is validated against.
    """

    JSON_SCHEMA_VERBATIM = "json_schema_verbatim"
    NATURAL_LANGUAGE_SUMMARY = "natural_language_summary"
    EXAMPLE_INSTANCE = "example_instance"


# ---------------------------------------------------------------------------
# Slot / variable enums
# ---------------------------------------------------------------------------


class SlotSourceBinding(StrEnum):
    """Where a render-time slot's value comes from."""

    USER_INPUT = "user_input"
    AGENT_CONTEXT = "agent_context"
    CONVERSATION_HISTORY = "conversation_history"
    TOOL_OUTPUT = "tool_output"
    STATIC = "static"


class PiiPolicy(StrEnum):
    """How a slot's value is treated when it may contain PII."""

    ALLOW = "allow"
    REDACT = "redact"
    REJECT = "reject"


class SlotType(StrEnum):
    """Value type of a slot, used for render-time validation."""

    STRING = "string"
    NUMBER = "number"
    BOOLEAN = "boolean"
    ARRAY = "array"
    OBJECT = "object"


# ---------------------------------------------------------------------------
# Output contract enums
# ---------------------------------------------------------------------------


class EnforcementMode(StrEnum):
    """How the destination is asked to conform to the output schema.

    ``segment_definition_array`` is the TwelveLabs Pegasus shape: the schema is
    decomposed into N independent segment definitions rather than requested as
    one structured response.
    """

    NATIVE_STRUCTURED_OUTPUT = "native_structured_output"
    NATIVE_TOOL_SCHEMA = "native_tool_schema"
    PROMPT_INSTRUCTED = "prompt_instructed"
    POST_HOC_VALIDATE = "post_hoc_validate"
    SEGMENT_DEFINITION_ARRAY = "segment_definition_array"


class OnUnsupported(StrEnum):
    """What to do when the chosen destination cannot honour ``enforcement_mode``."""

    REJECT_DESTINATION = "reject_destination"
    DEGRADE_TO_PROMPT_INSTRUCTION = "degrade_to_prompt_instruction"
    VALIDATE_AND_RETRY = "validate_and_retry"


# ---------------------------------------------------------------------------
# Invocation context enums
# ---------------------------------------------------------------------------


class InvocationMode(StrEnum):
    """The shape of the call the prompt is authored for."""

    SINGLE_SHOT = "single_shot"
    AGENT_STEP = "agent_step"
    WORKFLOW_NODE = "workflow_node"
    CHAT_TURN = "chat_turn"


class HistoryPolicyKind(StrEnum):
    """How prior conversation turns are folded into the render."""

    NONE = "none"
    FULL = "full"
    WINDOWED = "windowed"
    SUMMARIZED = "summarized"


class ExecutionSource(StrEnum):
    """Origin of a recorded prompt execution."""

    PIPELINE = "pipeline"
    MODELS_SERVICE = "models_service"
    AGENT = "agent"
    TEST = "test"


# ---------------------------------------------------------------------------
# Value objects
# ---------------------------------------------------------------------------


class ModalityIo(InternalModel):
    """Declared input/output modalities of a prompt."""

    input: list[InputModality] = Field(default_factory=list)
    output: list[OutputModality] = Field(default_factory=list)


class CapabilityRequirements(InternalModel):
    """Destination capabilities the prompt requires.

    These are computed from the prompt's own content at publish time and carried
    into the IR, so the Models Service can gate a destination without having to
    re-read the template.
    """

    needs_roles: bool = False
    needs_tool_use: bool = False
    needs_multimodal: bool = False
    needs_streaming: bool = False
    needs_json_output: bool = False
    needs_time_based_segmentation: bool = False
    needs_entity_anchor: bool = False


class SchemaRef(InternalModel):
    """Reference to a Schema Service BLOCK MAJOR.

    **Two fields, not three.** V1 addressed a schema as
    ``(typedSchema, schemaId, major)`` because its identity was its mount location, so the
    typed sub-collection was part of the address. A V2 block id is globally unique and carries
    its own plane, so there is nothing left for ``typedSchema`` to disambiguate — and keeping
    it would preserve a field whose only possible effect is to be wrong.

    A prompt declaring an output shape is declaring a FIELD SET, which is exactly what a block
    major is. That is why this points at a block rather than at a profile set: a profile set
    describes a whole composed instance, which is not what an output contract constrains.

    Pinning by MAJOR remains deliberate. In V2 a major *is* the version, and it is immutable
    once published — so a pinned major cannot change under a prompt, and moving to a new one is
    an explicit republish rather than something a schema author can do to a live prompt.
    """

    block_id: str
    major: int


class EntityRef(InternalModel):
    """A named visual-entity anchor.

    Mirrors the Pegasus ``media_sources`` + inline ``<@name>`` convention: the
    entity is uploaded/registered once as a named media source and then referred
    to by name inside the prompt body. Several entity refs may appear in one
    segment to express co-presence ("is ``<@alice>`` in frame with ``<@bob>``").
    """

    name: str
    media_type: InputModality = InputModality.IMAGE
    media_url: str = ""
    description: str = ""


class Segment(InternalModel):
    """One ordered piece of a prompt.

    Replaces the single text blob: a prompt is an ordered list of segments, each
    with its own role, content type, and body. This is what makes a prompt
    expressible for destinations that have no role concept and for multimodal
    destinations that interleave media with text.
    """

    segment_id: str = ""
    role: SegmentRole = SegmentRole.USER
    content_type: SegmentContentType = SegmentContentType.TEXT
    template_body: str = ""
    order: int = 0
    conditional: str | None = None
    cacheable: bool = False

    # content_type == schema_ref
    schema_ref: SchemaRef | None = None
    render_as: SchemaRenderAs | None = None

    # content_type == entity_ref (may be several per segment for co-presence)
    entity_refs: list[EntityRef] = Field(default_factory=list)

    # content_type in {image_ref, video_ref, audio_ref, file_ref}
    media_url: str | None = None

    # content_type == json_schema
    json_schema: dict[str, Any] | None = None


class TemplateVariable(InternalModel):
    """An import-time structural substitution.

    ``substitute_into`` is a structural pointer naming the field this value
    replaces (for example ``segments[0].template_body`` or
    ``output_contract.schema_ref.block_id``). Frozen at publish: a template
    variable is part of the template's shape, not a runtime input.
    """

    name: str
    substitute_into: str
    value: Any | None = None
    description: str = ""
    required: bool = True
    frozen: bool = True


class Slot(InternalModel):
    """A render-time value injection.

    Referenced from a segment body as ``{{slot_name}}``. Unlike a template
    variable, a slot never changes the template's structure — it only supplies a
    value, under a declared source, PII policy, and length bound.
    """

    name: str
    type: SlotType = SlotType.STRING
    source_binding: SlotSourceBinding = SlotSourceBinding.USER_INPUT
    pii_policy: PiiPolicy = PiiPolicy.ALLOW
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


class SchemaBinding(InternalModel):
    """The Schema Service block a segment definition extracts INTO.

    Addressed by **namespace** (``editorial.stories``) — the block's immutable wire
    identity, identical in every tenant — rather than by block id, which is minted per
    tenant, so a shipped template can name it. ``major`` is optional on a draft: publish
    pins the latest active major and records its ``block_id``, and the published version
    is frozen against exactly that major.
    """

    namespace: str
    major: int | None = None
    block_id: str | None = None


class FieldGuidance(InternalModel):
    """How to extract one block field: the model-facing instruction.

    The schema owns the field's name, type and vocabulary; this owns what the model is
    told. ``values`` gives the meaning of each vocabulary value (every value the block
    admits must have one), because an undefined enum value is the model's to interpret.
    """

    description: str = ""
    values: dict[str, str] = Field(default_factory=dict)


class SegmentDefinition(InternalModel):
    """One Pegasus-style segment definition.

    A decomposed slice of the output schema that the destination bills as an
    independent full pass over the media. ``fields`` is the flattened field
    shape; ``time_ranges`` optionally narrows this definition to spans of the
    asset.
    """

    name: str
    prompt: str = ""
    #: The field shape Pegasus receives. Written by the author for an unbound
    #: definition; DERIVED from ``schema_binding`` + ``field_guidance`` for a bound one
    #: (at publish, and at draft compile), so it never has to be kept in step by hand.
    fields: dict[str, Any] = Field(default_factory=dict)
    time_ranges: list[dict[str, Any]] = Field(default_factory=list)
    max_tokens: int | None = None
    schema_binding: SchemaBinding | None = None
    #: Keyed by the block's payload names, in the order Pegasus sees them. Only the fields
    #: named here are extracted; a block field with no guidance is not asked for.
    field_guidance: dict[str, FieldGuidance | str] = Field(default_factory=dict)
    #: ``partition``: the segments tile the whole source, no gaps and no overlaps.
    #: ``sparse``: only the spans that match. The rule the model reads is generated from
    #: this (``domain.segmentation``), never written by the author.
    coverage: Literal["sparse", "partition"] = "sparse"

    # -- field order survives storage ---------------------------------------
    #
    # The model writes its answer one field at a time, each conditioned on those before
    # it, so an author orders fields on purpose (describe first, classify after, rate
    # confidence last). A DynamoDB map does not keep key order, so every stored draft and
    # version came back in an arbitrary order and Pegasus received that. The order is
    # therefore written beside each map as a list (which DynamoDB keeps) and restored on
    # read. Wrap-serialized so ANY dump records the current order — including a
    # ``model_copy`` that skipped validation.

    @model_validator(mode="before")
    @classmethod
    def _restore_stored_order(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        data = dict(data)
        for key, order_key in (("fields", "field_order"), ("field_guidance", "guidance_order")):
            order = data.pop(order_key, None)
            mapping = data.get(key)
            if (
                isinstance(order, list)
                and isinstance(mapping, dict)
                and set(order) == set(mapping)
                and len(order) == len(mapping)
            ):
                data[key] = {name: mapping[name] for name in order}
        return data

    @model_serializer(mode="wrap")
    def _record_order(self, handler: Any) -> Any:
        out = handler(self)
        if isinstance(out, dict):
            out["field_order"] = list(self.fields)
            out["guidance_order"] = list(self.field_guidance)
        return out


class OutputContract(InternalModel):
    """The prompt's output-conformance contract.

    This is the *output conformance* mechanism: a pinned dependency edge on a
    managed schema plus instructions on how to ask the destination to honour it.
    Distinct from ``segment.content_type == schema_ref``, which merely renders a
    schema into the prompt as text.

    ``pass_count`` is what the cost gate reads: Pegasus bills each segment
    definition as an independent full video pass, so a 12-definition contract on
    a 90-minute asset is 12 full passes, not one.
    """

    schema_ref: SchemaRef | None = None
    json_schema: dict[str, Any] | None = None
    enforcement_mode: EnforcementMode = EnforcementMode.NATIVE_STRUCTURED_OUTPUT
    on_unsupported: OnUnsupported = OnUnsupported.REJECT_DESTINATION
    pass_count: int = 1
    segment_definitions: list[SegmentDefinition] = Field(default_factory=list)
    #: Where segment times come from. ``video_model``: the model watches the media and
    #: reports them (TwelveLabs Pegasus; the definitions are the request).
    #: ``transcript_cues``: a text model reads a timed transcript and every boundary is
    #: one of its cue times; the timelines, rules and answer schema are generated from
    #: the definitions (``domain.segmentation``).
    time_source: Literal["video_model", "transcript_cues"] = "video_model"


class HistoryPolicy(InternalModel):
    """How prior turns are folded in at render time."""

    kind: HistoryPolicyKind = HistoryPolicyKind.NONE
    window: int | None = None


class ToolBinding(InternalModel):
    """A tool the prompt expects the destination to expose."""

    name: str
    description: str = ""
    input_schema: dict[str, Any] | None = None
    schema_ref: SchemaRef | None = None


class InvocationContext(InternalModel):
    """How the prompt expects to be invoked.

    ``guardrail_ref`` is a *binding requirement*, never a dangling
    tenant-specific identifier baked into the template: an unresolved guardrail
    surfaces in ``awaiting_bindings`` on the compile result so the caller can
    supply a tenant-local guardrail before invocation.
    """

    invocation_mode: InvocationMode = InvocationMode.SINGLE_SHOT
    history_policy: HistoryPolicy = Field(default_factory=HistoryPolicy)
    tool_bindings: list[ToolBinding] = Field(default_factory=list)
    guardrail_ref: str | None = None


# ---------------------------------------------------------------------------
# Content (shared by Draft and Version)
# ---------------------------------------------------------------------------


class PromptContent(InternalModel):
    """The versioned content of a prompt — shared shape of Draft and Version."""

    category: PromptCategory = PromptCategory.CHAT
    modality_io: ModalityIo = Field(default_factory=ModalityIo)
    capability_requirements: CapabilityRequirements = Field(default_factory=CapabilityRequirements)
    segments: list[Segment] = Field(default_factory=list)
    template_variables: list[TemplateVariable] = Field(default_factory=list)
    slots: list[Slot] = Field(default_factory=list)
    output_contract: OutputContract | None = None
    invocation_context: InvocationContext = Field(default_factory=InvocationContext)
    metadata: dict[str, Any] = Field(default_factory=dict)

    def ordered_segments(self) -> list[Segment]:
        """Segments in render order (stable on ties by list position)."""
        return [
            seg for _, seg in sorted(enumerate(self.segments), key=lambda p: (p[1].order, p[0]))
        ]


class Draft(PromptContent):
    """The single mutable working copy of a prompt's content (``#DRAFT`` item)."""

    prompt_id: str = ""
    tenant_id: str = ""
    base_version: int | None = None
    updated_at: str = ""
    updated_by: str = ""

    def to_api_response(self) -> dict[str, Any]:
        """Serialize for an API envelope (snake_case dict, dropping internals)."""
        return self.model_dump(mode="json", exclude_none=True, exclude={"tenant_id"})


class Version(PromptContent):
    """An immutable published version of a prompt (``#VERSION#{n}`` item)."""

    prompt_id: str = ""
    tenant_id: str = ""
    version: int = 0
    #: The prompt's display name and slug WHEN THIS VERSION WAS PUBLISHED. The
    #: catalog name may change later; a provenance stamp that cites this version
    #: snapshots these, so a reader never needs the catalog to label a value and
    #: can correlate renames through the prompt's name history.
    name: str = ""
    slug: str = ""
    status: VersionStatus = VersionStatus.PUBLISHED
    release_notes: str = ""
    deprecation_message: str | None = None
    released_at: str = ""
    published_by: str = ""
    created_at: str = ""
    created_by: str = ""

    def to_api_response(self) -> dict[str, Any]:
        """Serialize for an API envelope (snake_case dict, dropping internals)."""
        return self.model_dump(mode="json", exclude_none=True, exclude={"tenant_id"})


class PromptMetadata(InternalModel):
    """Prompt catalog item (``PROMPT#{promptId}`` metadata record).

    ``category`` here is a denormalized copy of the latest published version's
    category, for catalog filtering. It is *not* the catalog ``kind`` facet.
    """

    prompt_id: str
    tenant_id: str
    name: str
    slug: str = ""
    description: str = ""
    category: PromptCategory = PromptCategory.CHAT
    tags: list[str] = Field(default_factory=list)
    modality_io: ModalityIo = Field(default_factory=ModalityIo)
    capability_requirements: CapabilityRequirements = Field(default_factory=CapabilityRequirements)
    latest_published_version: int | None = None
    aliases: dict[str, int] = Field(default_factory=dict)
    status: PromptStatus = PromptStatus.DRAFT
    owner: str = ""
    team_id: str | None = None
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    updated_by: str = ""
    deleted_at: str | None = None
    deleted_by: str | None = None
    scheduled_purge_at: str | None = None
    #: Current revision of the display-name timeline (``NAMEREV#`` rows). 1 at
    #: creation; the rename transaction conditions on it.
    name_revision: int = 1
    #: Every display name before the current one, oldest first — denormalised from
    #: the timeline so the catalog search matches a past name.
    previous_names: list[str] = Field(default_factory=list)

    @property
    def is_system_owned(self) -> bool:
        """Whether the prompt is owned by the read-only ``system`` account."""
        return self.owner == "system"

    def to_api_response(self) -> dict[str, Any]:
        """Serialize for an API envelope (snake_case dict)."""
        return self.model_dump(mode="json", exclude_none=True, exclude={"tenant_id"})


# ---------------------------------------------------------------------------
# Intermediate representation
# ---------------------------------------------------------------------------


class IrPart(InternalModel):
    """One provider-agnostic content part inside an IR message.

    Deliberately *not* a provider shape: no ``source.bytes``, no ``inlineData``,
    no ``image_url``. The Models Service translates these into wire format per
    destination.
    """

    type: SegmentContentType = SegmentContentType.TEXT
    text: str | None = None
    media_url: str | None = None
    media_type: str | None = None
    entity_name: str | None = None
    json_schema: dict[str, Any] | None = None
    cacheable: bool = False


class IrMessage(InternalModel):
    """One role-tagged group of parts in the IR."""

    role: SegmentRole = SegmentRole.USER
    parts: list[IrPart] = Field(default_factory=list)


class IntermediateRepresentation(InternalModel):
    """The provider-agnostic render result the Models Service translates.

    This is the whole contract between the two services. If a field here names a
    provider concept, the boundary has leaked.
    """

    messages: list[IrMessage] = Field(default_factory=list)
    entity_anchors: list[EntityRef] = Field(default_factory=list)
    estimated_tokens: int = 0


class CompileResult(InternalModel):
    """What ``/compile`` returns.

    Carries the IR plus everything the Models Service needs to select and gate a
    destination without reading prompt internals.
    """

    prompt_id: str
    version: int
    alias: str | None = None
    #: The prompt's display name and slug AT COMPILE TIME. The Models service
    #: snapshots them onto the invocation (``ResourceSnapshot.nameAtWrite``) so a
    #: value's provenance can be labelled without a catalog lookup.
    name: str = ""
    slug: str = ""
    category: PromptCategory = PromptCategory.CHAT
    modality_io: ModalityIo = Field(default_factory=ModalityIo)
    capability_requirements: CapabilityRequirements = Field(default_factory=CapabilityRequirements)
    ir: IntermediateRepresentation = Field(default_factory=IntermediateRepresentation)
    tool_definitions: list[dict[str, Any]] = Field(default_factory=list)
    output_contract: OutputContract | None = None
    resolved_output_schema: dict[str, Any] | None = None
    awaiting_bindings: list[dict[str, Any]] = Field(default_factory=list)
    invocation_context: InvocationContext = Field(default_factory=InvocationContext)
    redacted_slots: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Validation results
# ---------------------------------------------------------------------------


class BindingValidation(InternalModel):
    """What a consumer learns about binding a prompt BEFORE it runs.

    The contract between a workflow node's ``slots`` map and the prompt's declared
    slots, checked by name at author time — values are ``{{path}}`` expressions the
    node resolves at execution and cannot be typed here. ``resolved_against`` says
    whether the published version or the draft was consulted: a prompt with no
    published version is still bindable while it is being authored (and while an
    import is mid-flight, where the pipeline can be created before the prompt is
    published), so the draft stands in and the caller is told so.
    """

    prompt_id: str
    slug: str = ""
    version: int | None = None
    alias: str | None = None
    resolved_against: str = "version"
    slots: list[Slot] = Field(default_factory=list)
    unknown_slots: list[str] = Field(default_factory=list)
    missing_required_slots: list[str] = Field(default_factory=list)
    modality_io: ModalityIo = Field(default_factory=ModalityIo)
    capability_requirements: CapabilityRequirements = Field(default_factory=CapabilityRequirements)
    output_contract: OutputContract | None = None

    @property
    def valid(self) -> bool:
        return not self.unknown_slots and not self.missing_required_slots


class ValidationIssue(InternalModel):
    """A single validation error or warning."""

    code: str
    message: str
    field: str | None = None
    segment_id: str | None = None
    line: int | None = None
    column: int | None = None


class DraftValidation(InternalModel):
    """The outcome of validating a draft."""

    valid: bool = True
    errors: list[ValidationIssue] = Field(default_factory=list)
    warnings: list[ValidationIssue] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def get_current_timestamp() -> str:
    """Return the current UTC timestamp in ISO-8601 with a ``Z`` suffix."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")
