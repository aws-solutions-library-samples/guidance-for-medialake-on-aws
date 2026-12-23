"""Prompt Service v3 domain models — pure Python, no AWS imports.

The Prompt Service owns provider-agnostic prompt storage, validation and
rendering into an **intermediate representation (IR)**. It never imports a
provider SDK and never emits a provider field name. Destination selection,
IR-to-wire translation, transport and response normalization belong to the
Models Service.

Storage/domain entities inherit ``InternalModel`` (snake_case, ``extra="ignore"``)
so they hydrate directly from DynamoDB items via ``model_validate(item)`` and
silently drop structural keys (``PK``/``SK``/``GSI*``). The API boundary converts
to camelCase on the wire — domain and infra code never see camelCase.

Design: **one body, typed variables.** A prompt is text; everything
dynamic is a variable detected from that text. Structure the author does not need
(input modalities, ``needs``, token estimate) is derived, never authored.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, field_validator, model_serializer, model_validator

from shared_utilities.models import InternalModel

# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class PromptType(StrEnum):
    """Chosen at creation and fixed afterwards."""

    STANDARD = "standard"
    SEGMENTATION = "segmentation"


class Produces(StrEnum):
    """What a standard prompt produces."""

    TEXT = "text"
    JSON = "json"
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"


class VariableType(StrEnum):
    """Variable types."""

    TEXT = "text"
    NUMBER = "number"
    BOOLEAN = "boolean"
    LIST = "list"
    OBJECT = "object"
    MESSAGES = "messages"
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"
    FILE = "file"
    VOICE = "voice"
    CHARACTER = "character"
    STYLE = "style"


MEDIA_VARIABLE_TYPES = frozenset(
    {VariableType.IMAGE, VariableType.VIDEO, VariableType.AUDIO, VariableType.FILE}
)
LIBRARY_VARIABLE_TYPES = frozenset({VariableType.VOICE, VariableType.CHARACTER, VariableType.STYLE})


class MediaPurpose(StrEnum):
    """Why a media variable is given to the model — closed vocabulary."""

    CONTEXT = "context"
    SOURCE = "source"
    REFERENCE = "reference"
    SUBJECT = "subject"
    STYLE = "style"
    MASK = "mask"
    CONTROL = "control"
    FIRST_FRAME = "first_frame"
    LAST_FRAME = "last_frame"
    VOICE = "voice"
    DRIVING_AUDIO = "driving_audio"


class ControlType(StrEnum):
    DEPTH = "depth"
    EDGES = "edges"
    POSE = "pose"
    SEGMENTATION = "segmentation"
    OTHER = "other"


class Accepts(StrEnum):
    """Which asset representation a media variable wants."""

    PROXY = "proxy"
    ORIGINAL = "original"


#: The default representation per purpose. Audio ``context`` is proxy,
#: ``voice`` and ``driving_audio`` original — same table, the purposes differ.
DEFAULT_ACCEPTS: dict[MediaPurpose, Accepts] = {
    MediaPurpose.CONTEXT: Accepts.PROXY,
    MediaPurpose.REFERENCE: Accepts.PROXY,
    MediaPurpose.SUBJECT: Accepts.PROXY,
    MediaPurpose.STYLE: Accepts.PROXY,
    MediaPurpose.SOURCE: Accepts.ORIGINAL,
    MediaPurpose.MASK: Accepts.ORIGINAL,
    MediaPurpose.CONTROL: Accepts.ORIGINAL,
    MediaPurpose.FIRST_FRAME: Accepts.ORIGINAL,
    MediaPurpose.LAST_FRAME: Accepts.ORIGINAL,
    MediaPurpose.VOICE: Accepts.ORIGINAL,
    MediaPurpose.DRIVING_AUDIO: Accepts.ORIGINAL,
}


class CacheMode(StrEnum):
    AUTO = "auto"
    OFF = "off"


class TimeSource(StrEnum):
    """Where a segmentation prompt's segment times come from."""

    VIDEO_MODEL = "video_model"
    TRANSCRIPT_CUES = "transcript_cues"


class Coverage(StrEnum):
    SPARSE = "sparse"
    PARTITION = "partition"


class FieldType(StrEnum):
    """Definition field types."""

    STRING = "string"
    NUMBER = "number"
    INTEGER = "integer"
    BOOLEAN = "boolean"
    ARRAY = "array"
    TIMESTAMP = "timestamp"
    TIME_ARRAY = "time_array"


class PromptStatus(StrEnum):
    """A prompt is active or archived."""

    ACTIVE = "active"
    ARCHIVED = "archived"


class Bump(StrEnum):
    MAJOR = "major"
    MINOR = "minor"
    PATCH = "patch"


class ExecutionSource(StrEnum):
    """Origin of a recorded prompt execution."""

    PIPELINE = "pipeline"
    MODELS_SERVICE = "models_service"
    AGENT = "agent"
    CHAT = "chat"
    TEST = "test"


class InputModality(StrEnum):
    TEXT = "text"
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"
    FILE = "file"


#: Reserved, read-only label for the newest version of any major.
LATEST_LABEL = "latest"


# ---------------------------------------------------------------------------
# Content value objects
# ---------------------------------------------------------------------------


class MediaCount(InternalModel):
    """How many items a media variable takes."""

    min: int = 1
    max: int = 1


class Variable(InternalModel):
    """A declared (or detected) input of the prompt."""

    name: str
    type: VariableType = VariableType.TEXT
    required: bool = True
    description: str = ""
    default: Any | None = None
    allowed_values: list[Any] | None = None
    min: float | None = None
    max: float | None = None
    max_length: int | None = None
    # media types only
    purpose: MediaPurpose | None = None
    control_type: ControlType | None = None
    count: MediaCount | None = None
    strength: float | None = None
    accepts: Accepts | None = None
    # messages only
    window: int | None = None

    @model_validator(mode="after")
    def _media_defaults(self) -> Variable:
        if self.type in MEDIA_VARIABLE_TYPES:
            if self.purpose is None:
                self.purpose = MediaPurpose.CONTEXT
            if self.count is None:
                self.count = MediaCount()
        return self

    @property
    def is_media(self) -> bool:
        return self.type in MEDIA_VARIABLE_TYPES

    @property
    def is_library(self) -> bool:
        return self.type in LIBRARY_VARIABLE_TYPES

    @property
    def effective_accepts(self) -> Accepts | None:
        if not self.is_media:
            return None
        return self.accepts or DEFAULT_ACCEPTS[self.purpose or MediaPurpose.CONTEXT]


class SchemaRef(InternalModel):
    """Reference to a Schema Service block major, pinned at publish."""

    block_id: str
    major: int


class Output(InternalModel):
    """The declared output schema and how strictly it is enforced."""

    schema_ref: SchemaRef | None = None
    json_schema: dict[str, Any] | None = None
    strict: bool = False


class VoiceSettings(InternalModel):
    stability: float | None = None
    similarity: float | None = None
    style: float | None = None
    speed: float | None = None


class Settings(InternalModel):
    """Neutral model settings a prompt recommends; a caller always overrides."""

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
    voice_settings: VoiceSettings | None = None

    def set_fields(self) -> dict[str, Any]:
        """Only the settings the author set."""
        return self.model_dump(mode="json", exclude_none=True)


class ModelRef(InternalModel):
    """An alias (preferred) or a direct model reference."""

    alias: str | None = None
    model_id: str | None = None
    provider_id: str | None = None


class Recommended(InternalModel):
    model: ModelRef | None = None
    settings: Settings = Field(default_factory=Settings)


class SegmentDuration(InternalModel):
    min: float | None = None
    max: float | None = None


class SchemaBinding(InternalModel):
    """The Schema Service block a definition extracts INTO.

    Addressed by **namespace** (``editorial.stories``) — the block's immutable wire
    identity, identical in every tenant — rather than by block id, which is minted per
    tenant, so a shipped template can name it. ``major`` is optional on a draft: publish
    pins the latest active major and records its ``block_id``.
    """

    namespace: str
    major: int | None = None
    block_id: str | None = None


class FieldGuidance(InternalModel):
    """How to extract one block field: the model-facing instruction."""

    description: str = ""
    values: dict[str, str] = Field(default_factory=dict)


class Definition(InternalModel):
    """One segmentation definition — a full pass over the media.

    ``fields`` is kept as an ordered mapping ``name → {type, description, enum?, items?}``
    (the shape Pegasus receives); the API accepts and returns it as a list of
    ``{name, type, description, enum?, items?}`` so authors keep the order they wrote.
    For a schema-bound definition ``fields`` is DERIVED from the block plus
    ``field_guidance`` (at publish and at draft compile), never written by hand.
    """

    id: str
    description: str = ""
    coverage: Coverage = Coverage.SPARSE
    time_ranges: list[dict[str, Any]] = Field(default_factory=list)
    #: ≤ 4 image variables with purpose ``reference``, referenced as ``<@name>``.
    reference_images: list[str] = Field(default_factory=list)
    fields: dict[str, Any] = Field(default_factory=dict)
    schema_binding: SchemaBinding | None = None
    field_guidance: dict[str, FieldGuidance | str] = Field(default_factory=dict)

    # -- field order survives storage ---------------------------------------
    #
    # The model writes its answer one field at a time, each conditioned on those before
    # it, so an author orders fields on purpose. A DynamoDB map does not keep key order,
    # so the order is written beside each map as a list (which DynamoDB keeps) and
    # restored on read. A list of ``{name, …}`` objects (the API shape) is accepted too.

    @model_validator(mode="before")
    @classmethod
    def _restore_stored_order(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        data = dict(data)
        fields = data.get("fields")
        if isinstance(fields, list):
            data["fields"] = {
                str(f["name"]): {k: v for k, v in f.items() if k != "name"}
                for f in fields
                if isinstance(f, dict) and "name" in f
            }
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

    def field_list(self) -> list[dict[str, Any]]:
        """``fields`` in the API shape, in author order."""
        return [{"name": name, **spec} for name, spec in self.fields.items()]


# ---------------------------------------------------------------------------
# Content (shared by Draft and Version)
# ---------------------------------------------------------------------------


class PromptContent(InternalModel):
    """The versioned content of a prompt — shared shape of Draft and Version."""

    prompt_type: PromptType = PromptType.STANDARD
    variables: list[Variable] = Field(default_factory=list)
    cache: CacheMode = CacheMode.AUTO
    recommended: Recommended | None = None
    # standard
    body: str = ""
    produces: Produces = Produces.TEXT
    output: Output | None = None
    #: Reserved: a prompt carrying it is rejected by validation.
    variants: Any | None = None
    # segmentation
    time_source: TimeSource = TimeSource.VIDEO_MODEL
    instructions: str | None = None
    segment_duration: SegmentDuration | None = None
    definitions: list[Definition] = Field(default_factory=list)

    @field_validator("body", mode="before")
    @classmethod
    def _none_body(cls, value: Any) -> Any:
        return "" if value is None else value

    def variable(self, name: str) -> Variable | None:
        return next((v for v in self.variables if v.name == name), None)

    @property
    def media_variables(self) -> list[Variable]:
        return [v for v in self.variables if v.is_media]

    @property
    def text_source(self) -> str:
        """The template body the compiler renders for this prompt type."""
        if self.prompt_type == PromptType.SEGMENTATION:
            return self.instructions or ""
        return self.body


class Draft(PromptContent):
    """The single mutable working copy of a prompt's content (``#DRAFT`` item)."""

    prompt_id: str = ""
    tenant_id: str = ""
    base_version: str | None = None
    updated_at: str = ""
    updated_by: str = ""

    def to_api_response(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True, exclude={"tenant_id"})


class Version(PromptContent):
    """An immutable published version (``#VERSION#{MMMMMM}.{mmmmmm}.{pppppp}`` item)."""

    prompt_id: str = ""
    tenant_id: str = ""
    version: str = ""
    bump: Bump = Bump.MAJOR
    #: The prompt's display name and slug WHEN THIS VERSION WAS PUBLISHED, so a
    #: provenance stamp never needs the catalog to label a value.
    name: str = ""
    slug: str = ""
    release_notes: str = ""
    published_at: str = ""
    published_by: str = ""
    content_digest: str = ""
    signature_digest: str = ""
    #: Set when the version came from a template import.
    source_template_version: str | None = None

    def to_api_response(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True, exclude={"tenant_id"})


class Needs(InternalModel):
    """What a prompt needs from a model, derived from its content."""

    input_modalities: list[InputModality] = Field(default_factory=list)
    media_by_purpose: dict[str, int] = Field(default_factory=dict)
    inline_references: bool = False
    json_output: bool = False
    roles: bool = False
    segmentation: bool = False
    pass_count: int = 0
    library_kinds: list[str] = Field(default_factory=list)


class Derived(InternalModel):
    """Catalog facets computed from the published content (never authored)."""

    input_modalities: list[InputModality] = Field(default_factory=list)
    produces: str = Produces.TEXT.value
    needs: Needs = Field(default_factory=Needs)


class PromptMetadata(InternalModel):
    """Prompt catalog item (``PROMPT#{promptId}`` metadata record)."""

    prompt_id: str
    tenant_id: str
    name: str
    slug: str = ""
    description: str = ""
    prompt_type: PromptType = PromptType.STANDARD
    tags: list[str] = Field(default_factory=list)
    derived: Derived = Field(default_factory=Derived)
    latest_version: str | None = None
    latest_by_major: dict[str, str] = Field(default_factory=dict)
    #: ``name → exact version``; ``latest`` is maintained by publish.
    labels: dict[str, str] = Field(default_factory=dict)
    status: PromptStatus = PromptStatus.ACTIVE
    owner: str = ""
    team_id: str | None = None
    #: The template version the prompt was imported from, if any.
    source_template_version: str | None = None
    source_template_id: str | None = None
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    updated_by: str = ""
    deleted_at: str | None = None
    deleted_by: str | None = None
    scheduled_purge_at: str | None = None
    #: Current revision of the display-name timeline (``NAMEREV#`` rows).
    name_revision: int = 1
    previous_names: list[str] = Field(default_factory=list)

    @property
    def is_system_owned(self) -> bool:
        return self.owner == "system"

    @property
    def archived(self) -> bool:
        return self.status == PromptStatus.ARCHIVED

    def to_api_response(self) -> dict[str, Any]:
        out = self.model_dump(mode="json", exclude_none=True, exclude={"tenant_id"})
        out["archived"] = self.archived
        return out


class Binding(InternalModel):
    """A pipeline node's reference to this prompt (``PROMPT#{id}#BINDING#…`` row)."""

    prompt_id: str
    pipeline_id: str
    node_id: str
    pipeline_name: str = ""
    #: The reference exactly as the node stores it (id or slug).
    prompt_ref: str = ""
    range: str | None = None
    label: str | None = None
    version: str | None = None
    #: The node's own model reference (``{alias}`` or ``{provider_id, model_id}``), so a
    #: change to an alias can find every node that follows it.
    model: dict[str, Any] | None = None
    updated_at: str = ""

    @property
    def binding_id(self) -> str:
        return f"{self.pipeline_id}#{self.node_id}"


class ValidationIssue(InternalModel):
    """A single validation error or warning."""

    code: str
    message: str
    field: str | None = None
    definition_id: str | None = None
    line: int | None = None
    column: int | None = None


# ---------------------------------------------------------------------------
# Intermediate representation
# ---------------------------------------------------------------------------


class AssetRef(InternalModel):
    """A media value: an asset reference or a URL. Never presigned here."""

    kind: Literal["asset", "url"] = "asset"
    asset_id: str | None = None
    accepts: Accepts | None = None
    url: str | None = None


class LibraryRef(InternalModel):
    collection_id: str
    kind: Literal["voice", "character", "style"]


class TextPart(InternalModel):
    type: Literal["text"] = "text"
    text: str = ""
    cache_boundary: bool = False


class MediaPart(InternalModel):
    type: Literal["image", "video", "audio", "file", "voice", "character", "style"] = "image"
    name: str = ""
    purpose: MediaPurpose | None = None
    control_type: ControlType | None = None
    strength: float | None = None
    ref: AssetRef | None = None
    library: LibraryRef | None = None
    #: A provider resource id supplied directly — restricts the run to that provider.
    resource_id: str | None = None


class IrMessage(InternalModel):
    role: Literal["system", "user", "assistant", "tool"] = "user"
    parts: list[TextPart | MediaPart] = Field(default_factory=list)


class IntermediateRepresentation(InternalModel):
    """The provider-agnostic render result the Models Service translates."""

    messages: list[IrMessage] = Field(default_factory=list)


class SegmentationBlock(InternalModel):
    """The compiled definitions the Models Service sends to a segmentation model."""

    time_source: TimeSource = TimeSource.VIDEO_MODEL
    segment_duration: SegmentDuration | None = None
    definitions: list[Definition] = Field(default_factory=list)


class ResolvedOutput(InternalModel):
    resolved_schema: dict[str, Any] | None = None
    strict: bool = False


class CompileResult(InternalModel):
    """What ``/compile`` returns."""

    prompt_id: str
    version: str | None = None
    draft: bool = False
    label: str | None = None
    range: str | None = None
    name: str = ""
    slug: str = ""
    prompt_type: PromptType = PromptType.STANDARD
    produces: Produces = Produces.TEXT
    ir: IntermediateRepresentation = Field(default_factory=IntermediateRepresentation)
    segmentation: SegmentationBlock | None = None
    output: ResolvedOutput | None = None
    settings: Settings = Field(default_factory=Settings)
    recommended_model: ModelRef | None = None
    needs: Needs = Field(default_factory=Needs)
    estimated_tokens: int = 0
    content_digest: str = ""
    #: Non-blocking findings from the render (for example more ``{{cache}}`` markers
    #: than any model honours).
    warnings: list[ValidationIssue] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Validation and binding results
# ---------------------------------------------------------------------------


class DetectedVariableInfo(InternalModel):
    """A variable the body references and how."""

    name: str
    usages: list[str] = Field(default_factory=list)
    nested: dict[str, list[str]] = Field(default_factory=dict)
    declared: bool = False


class DraftValidation(InternalModel):
    valid: bool = True
    errors: list[ValidationIssue] = Field(default_factory=list)
    warnings: list[ValidationIssue] = Field(default_factory=list)
    detected_variables: list[DetectedVariableInfo] = Field(default_factory=list)


class BindingValidation(InternalModel):
    """What a consumer learns about binding a prompt BEFORE it runs.

    Checked by variable NAME at author time — values are ``{{path}}`` expressions the
    node resolves at execution. ``resolved_against`` says whether a version or the
    draft was consulted: a prompt with no published version is still bindable while
    it is being authored.
    """

    prompt_id: str
    slug: str = ""
    version: str | None = None
    label: str | None = None
    range: str | None = None
    resolved_against: str = "version"
    prompt_type: PromptType = PromptType.STANDARD
    produces: Produces = Produces.TEXT
    variables: list[Variable] = Field(default_factory=list)
    unknown_variables: list[str] = Field(default_factory=list)
    missing_required_variables: list[str] = Field(default_factory=list)
    needs: Needs = Field(default_factory=Needs)
    recommended: Recommended | None = None
    output: Output | None = None
    #: Pipelines bound to an older major than the newest one.
    update_available: bool = False

    @property
    def valid(self) -> bool:
        return not self.unknown_variables and not self.missing_required_variables


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def get_current_timestamp() -> str:
    """Return the current UTC timestamp in ISO-8601 with a ``Z`` suffix."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")
