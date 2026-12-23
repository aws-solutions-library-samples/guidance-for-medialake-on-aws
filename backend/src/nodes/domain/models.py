"""Node domain models — pure Python, no AWS imports.

Defines enums, Pydantic request models, domain entity dataclasses,
field descriptors (discriminated union), execution contract models,
and seeder input models for the Nodes Service.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from shared_utilities.compute_sizing import NodeCompute, compute_type_for_pattern
from shared_utilities.models import InternalModel, SourceManifestModel
from shared_utilities.parameters import (
    Parameter,
    generate_config_schema,
    parameter_defaults,
    validate_parameters,
)

# Relative, deliberately. The pipelines domain imports this module as
# ``nodes.domain.models``, and under that Lambda's flat sys.path a bare ``domain.``
# resolves to ``pipelines/domain`` — so an absolute import here breaks every pipelines
# suite with ModuleNotFoundError while the nodes suites stay green. A relative import
# resolves against this package either way.
from .asset_contract import NodeConsumes, NodeProduces
from .handles import Handle, HandleKind, OutputField, derived_types  # noqa: F401

# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class NodeCategory(StrEnum):
    """The 11 intent-based node categories.

    Categories describe *user intent* (what the node does), not execution mechanism. Step Functions
    state-type selection is keyed off ``execution_pattern`` + ``node_type``, not
    category (see pipelines ``sfn_generator``).
    """

    TRIGGER = "trigger"
    MEDIA_PROCESSING = "media_processing"
    CONTENT_ANALYSIS = "content_analysis"
    CONTENT_GENERATION = "content_generation"
    DATA_TRANSFORMATION = "data_transformation"
    REVIEW = "review"
    ENTITIES = "entities"
    """Entity lifecycle operations — create/find/link canonical entities and
    write entity-scoped versioned metadata (mirrors asset_operations for the
    entity scope owner)."""
    ASSET_OPERATIONS = "asset_operations"
    COLLECTIONS = "collections"
    """Collection operations — read, create, update and delete collections, and list,
    add, move and remove their items (assets, asset segments and entities)."""
    THIRD_PARTY_INTEGRATION = "third_party_integration"
    """Tenant-configured external services that fetch/enrich data into the pipeline.
    Egress/sink nodes wait for the parked Output category; send-email remains flow."""
    FLOW = "flow"


class ExecutionPattern(StrEnum):
    """How a node executes at runtime."""

    LAMBDA = "lambda"
    ECS_FARGATE = "ecs_fargate"
    # AWS Batch on EC2 GPU instances: the container tier for work that needs a
    # GPU (REDCODE decode) or more disk/time than Fargate offers. Compiles and
    # dispatches exactly like ecs_fargate; only the compute behind it differs.
    AWS_BATCH = "aws_batch"
    AGENTCORE = "agentcore"
    # Kept in sync with pipelines.domain.models.ExecutionPattern. Omitting
    # ``human_approval`` here silently un-registered the human-review node: the
    # catalog seeder validates every manifest against THIS enum and its
    # continue-on-error path turned the rejection into a single log line.
    HUMAN_APPROVAL = "human_approval"
    TASK_TOKEN = "task_token"
    EVENTBRIDGE = "eventbridge"


class LambdaProfile(StrEnum):
    """Lambda memory/timeout profiles a node may declare.

    Lambda allocates CPU in proportion to memory — 1,769 MB is exactly one vCPU
    and it scales linearly — so the ``VCPU_*`` rungs name what a node actually
    gets. Above one vCPU the extra allocation buys real threads, so concurrent
    work only runs genuinely in parallel from ``VCPU_2`` up; below a full core it
    time-slices against itself.

    ``API`` and ``API_PARALLEL`` are **deprecated for nodes**. Their 35 s timeout
    is not a workload judgement, it is API Gateway's 29 s integration limit plus
    buffer, and a node is invoked by Step Functions which has no such ceiling.
    They remain legal values so a third-party node already declaring one still
    resolves rather than falling back silently, but no first-party node may use
    them — see ``test_no_first_party_node_declares_an_api_profile``.

    A Lambda node names its profile in its ``compute`` block
    (:mod:`shared_utilities.compute_sizing`), which may override the profile's memory,
    timeout or /tmp individually.
    """

    API = "API"
    API_PARALLEL = "API_PARALLEL"
    BACKGROUND = "BACKGROUND"
    HEAVY = "HEAVY"
    LIGHT = "LIGHT"
    VCPU_1 = "VCPU_1"
    VCPU_2 = "VCPU_2"
    VCPU_4 = "VCPU_4"
    VCPU_6 = "VCPU_6"


class FieldType(StrEnum):
    """Supported field descriptor types for node configuration forms."""

    TEXT = "text"
    TEXTAREA = "textarea"
    NUMBER = "number"
    SELECT = "select"
    MULTISELECT = "multiselect"
    CHECKBOX = "checkbox"
    SLIDER = "slider"
    COLOR = "color"
    FILE = "file"
    JSON = "json"
    CODE = "code"
    VARIABLE = "variable"
    GROUP = "group"
    CONDITIONAL = "conditional"
    KEYVALUE = "keyvalue"
    # Agent shell (a reservation). Renders a graceful
    # disabled/empty-source state until the Agents Service ships.
    AGENT_REFERENCE = "agent_reference"
    # Tenant integration picker. Stores the selected
    # integrationId; the Deploy Lambda resolves it to a secretArn via the
    # Integration Service and injects it as a Lambda env var (fail closed).
    INTEGRATION_REFERENCE = "integration_reference"
    # A prompt-running node's ``slots`` map, rendered from the bound prompt's
    # declared slots (PromptSlotsField) rather than as a free key/value editor.
    PROMPT_SLOTS = "prompt_slots"


class NodeExecutionStatus(StrEnum):
    """Execution lifecycle statuses for a node run."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


# ---------------------------------------------------------------------------
# Regex patterns
# ---------------------------------------------------------------------------

NODE_ID_PATTERN = r"^[a-z][a-z0-9-]*[a-z0-9]$"
SEMVER_PATTERN = r"^\d+\.\d+\.\d+$"

# Layer-count limits. Mirrored from
# ``LambdaLayers.MAX_LAYERS_PER_FUNCTION`` / ``RESERVED_MIDDLEWARE_LAYERS`` /
# ``MAX_NODE_DECLARED_LAYERS`` in ``infra/constants/_layers.py``. The duplication
# is forced: that is a CDK package and is not deployed with this Lambda, so an
# import would fail at runtime. An infra test asserts the two copies agree.
#
# MAX_LAYERS_PER_FUNCTION is Lambda's hard ceiling — exceeding it is an
# InvalidParameterValueException at CreateFunction, not a soft limit.
MAX_LAYERS_PER_FUNCTION = 5
#: node-middleware-python + shared-utilities + AWS-managed Powertools.
RESERVED_MIDDLEWARE_LAYERS = 3
MAX_NODE_DECLARED_LAYERS = MAX_LAYERS_PER_FUNCTION - RESERVED_MIDDLEWARE_LAYERS


# ---------------------------------------------------------------------------
# Connection models
# ---------------------------------------------------------------------------


class NodeConnection(Handle):
    """A single input or output connection handle.

    The handle contract lives in :mod:`domain.handles`: a port declares `kinds`
    (closed vocabulary) and an optional `shape`, and the legacy ``types`` list
    every existing consumer reads is DERIVED from those — declared once, mirrored
    by one function, exactly as ``config_schema`` is derived from ``parameters``
    (R4/G4). 1,919 shipped edge ``dataType`` values and 62 backend modules read
    the mirror; nothing authors it.
    """

    @model_validator(mode="before")
    @classmethod
    def _drop_the_derived_mirror(cls, data: Any) -> Any:
        """Ignore an incoming ``types``, so the model can parse what it emits.

        ``types`` is a ``computed_field``, so it appears in every serialized
        handle — including the seeded catalog row. Without this, re-validating a
        stored row hits ``extra="forbid"``: the deploy worker's
        ``_parse_connections`` would swallow that in its graceful fallback and
        silently stop validating connections for every node in the pipeline.

        This is NOT a licence to author ``types`` in a manifest. That stays a bug,
        caught where it belongs — gate G15 fails on an authored mirror, with the
        manifest path in the message, instead of it being quietly accepted here.
        """
        if isinstance(data, dict) and "types" in data:
            data = {key: value for key, value in data.items() if key != "types"}
        return data

    @computed_field  # type: ignore[prop-decorator]
    @property
    def types(self) -> list[str]:
        """The derived legacy type list. Read-only: authoring it is the bug.

        A ``computed_field`` rather than a plain property plus a ``model_dump``
        override: pydantic serializes a NESTED model through its own serializer,
        which never calls the parent's override, so the override put ``types`` on
        a handle dumped directly and silently dropped it from every handle inside
        ``NodeConnections`` — which is every handle that actually reaches the
        catalog row or the API.
        """
        return derived_types(self)


class OutputTemplate(BaseModel):
    """Template for generating dynamic output handle names and labels."""

    name_prefix: str
    name_from: str | None = None
    name_pattern: str | None = None
    types: list[str] = Field(default_factory=lambda: ["any"])
    label_from: str | None = None
    label_pattern: str | None = None


class DynamicOutputSpec(BaseModel):
    """Specification for dynamically generated output handles.

    Supports field_driven (one output per array item) and count_driven
    (numbered outputs from 1..N) modes.
    """

    enabled: bool = False
    mode: Literal["field_driven", "count_driven"] = "field_driven"
    source_field: str
    output_template: OutputTemplate
    min_outputs: int = 0
    max_outputs: int = Field(default=20, le=20)
    static_outputs: list[str] = Field(default_factory=list)


class NodeConnections(BaseModel):
    """Typed connection handles for a node."""

    inputs: list[NodeConnection] = Field(default_factory=list)
    outputs: list[NodeConnection] = Field(default_factory=list)
    dynamic_outputs: DynamicOutputSpec | None = None


# ---------------------------------------------------------------------------
# Field descriptor types (discriminated union on "type")
# ---------------------------------------------------------------------------


class SelectOption(BaseModel):
    """Option for select/multiselect fields."""

    value: str
    label: str


class BaseFieldDescriptor(BaseModel):
    """Common fields shared by all field descriptors."""

    name: str
    type: FieldType
    label: str = ""
    required: bool = False
    description: str | None = None
    placeholder: str | None = None
    default_value: Any = None
    supports_variables: bool = False


class TextField(BaseFieldDescriptor):
    type: Literal[FieldType.TEXT] = FieldType.TEXT


class TextAreaField(BaseFieldDescriptor):
    type: Literal[FieldType.TEXTAREA] = FieldType.TEXTAREA


class NumberField(BaseFieldDescriptor):
    type: Literal[FieldType.NUMBER] = FieldType.NUMBER


class SelectField(BaseFieldDescriptor):
    type: Literal[FieldType.SELECT] = FieldType.SELECT
    options: list[SelectOption] = Field(default_factory=list)


class MultiselectField(BaseFieldDescriptor):
    type: Literal[FieldType.MULTISELECT] = FieldType.MULTISELECT
    options: list[SelectOption] = Field(default_factory=list)


class CheckboxField(BaseFieldDescriptor):
    type: Literal[FieldType.CHECKBOX] = FieldType.CHECKBOX


class SliderField(BaseFieldDescriptor):
    type: Literal[FieldType.SLIDER] = FieldType.SLIDER
    min: float = 0
    max: float = 100
    step: float = 1


class ColorField(BaseFieldDescriptor):
    type: Literal[FieldType.COLOR] = FieldType.COLOR


class FileField(BaseFieldDescriptor):
    type: Literal[FieldType.FILE] = FieldType.FILE
    accept: str | None = None
    max_size_mb: float | None = None


class JsonField(BaseFieldDescriptor):
    type: Literal[FieldType.JSON] = FieldType.JSON


class CodeField(BaseFieldDescriptor):
    type: Literal[FieldType.CODE] = FieldType.CODE
    language: str = ""


class VariableField(BaseFieldDescriptor):
    type: Literal[FieldType.VARIABLE] = FieldType.VARIABLE


class GroupField(BaseFieldDescriptor):
    type: Literal[FieldType.GROUP] = FieldType.GROUP
    children: list[Any] = Field(default_factory=list)


class ConditionalField(BaseFieldDescriptor):
    type: Literal[FieldType.CONDITIONAL] = FieldType.CONDITIONAL
    condition: dict[str, Any] = Field(default_factory=dict)
    then_fields: list[Any] = Field(default_factory=list)
    else_fields: list[Any] = Field(default_factory=list)


class KeyValueField(BaseFieldDescriptor):
    type: Literal[FieldType.KEYVALUE] = FieldType.KEYVALUE


class AgentReferenceField(BaseFieldDescriptor):
    """Reference to a deployed agent (agent shell).

    Registered early so the two agent placeholder nodes validate and
    agent nodes bolt on without rework. The UI renders a disabled/empty-source
    picker until the Agents Service exposes a selectable-agents endpoint.
    """

    type: Literal[FieldType.AGENT_REFERENCE] = FieldType.AGENT_REFERENCE


class IntegrationReferenceField(BaseFieldDescriptor):
    """Reference to a tenant integration.

    The canvas renders the integration picker (health-badged, filtered by
    ``integration_type``); the stored value is the selected ``integrationId``.
    At deploy the reference resolves to a Secrets Manager ARN through the
    Integration Service — unresolvable/inactive references fail the deploy
    closed. No execution-time resolution ever happens.
    """

    type: Literal[FieldType.INTEGRATION_REFERENCE] = FieldType.INTEGRATION_REFERENCE
    # Optional IntegrationType filter for the picker (e.g. "openai").
    integration_type: str | None = None


NodeFieldDescriptor = Annotated[
    TextField
    | TextAreaField
    | NumberField
    | SelectField
    | MultiselectField
    | CheckboxField
    | SliderField
    | ColorField
    | FileField
    | JsonField
    | CodeField
    | VariableField
    | GroupField
    | ConditionalField
    | KeyValueField
    | AgentReferenceField
    | IntegrationReferenceField,
    Field(discriminator="type"),
]


# ---------------------------------------------------------------------------
# IAM / migration models
# ---------------------------------------------------------------------------


class IamStatement(BaseModel):
    """A single IAM policy statement."""

    effect: str = "Allow"
    actions: list[str] = Field(default_factory=list)
    resources: list[str] = Field(default_factory=list)


class IamPolicy(BaseModel):
    """IAM policy attached to a node's execution role."""

    statements: list[IamStatement] = Field(default_factory=list)


class FieldTransform(BaseModel):
    """Describes how a field changes between versions."""

    old_name: str
    new_name: str | None = None
    transform: str | None = None


class MigrationFrom(BaseModel):
    """Migration descriptor from a previous version."""

    version: str
    automatic: bool = True
    rename_fields: dict[str, str] = Field(default_factory=dict)
    add_fields: dict[str, Any] = Field(default_factory=dict)
    remove_fields: list[str] = Field(default_factory=list)
    convert_fields: list[FieldTransform] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Shared validators
# ---------------------------------------------------------------------------


def _validate_node_id(v: str) -> str:
    if not re.match(NODE_ID_PATTERN, v):
        raise ValueError(f"node_id must match {NODE_ID_PATTERN}, got '{v}'")
    return v


def _validate_semver(v: str) -> str:
    if not re.match(SEMVER_PATTERN, v):
        raise ValueError(f"version must match semver {SEMVER_PATTERN}, got '{v}'")
    return v


def _validate_config_schema(v: dict[str, Any]) -> dict[str, Any]:
    if v.get("type") != "object":
        raise ValueError("configSchema must have type: 'object'")
    if "properties" not in v:
        raise ValueError("configSchema must have a 'properties' field")
    return v


def _validate_layer_names(v: list[str]) -> list[str]:
    """Validate the SHAPE of a manifest's ``layers`` field.

    Shape only — membership in the platform allowlist is the seeder's job, since
    the allowlist lives in ``infra/constants/`` and reaches this side through SSM.
    What is checkable here without any environment:

    - **A name, not an ARN.** An ARN in a manifest is unportable (it names an
      account, a region and a version) and would resolve to nothing at provision
      time, so it is rejected here rather than after a deploy.
    - **No duplicates.** Lambda counts a repeated layer twice against the
      five-layer ceiling, so ``["imaging-python", "imaging-python"]`` would consume
      the node's entire budget for one layer.
    - **At most two.** Every Python zip node already gets three layers
      (``node-middleware-python``, ``shared-utilities``, AWS-managed Powertools),
      and Lambda's ceiling is five. Caught here so a manifest cannot describe a
      function that cannot be created — and mirrored at provision time, where the
      real total is known and overflow must RAISE rather than truncate: a silently
      dropped layer is an ImportError at first invocation in a node that deployed
      cleanly.

    The ``MAX_NODE_DECLARED_LAYERS`` figure is duplicated from
    ``LambdaLayers`` for the import-boundary reason above; an infra test asserts
    the two agree.
    """
    if len(v) > MAX_NODE_DECLARED_LAYERS:
        raise ValueError(
            f"a node may declare at most {MAX_NODE_DECLARED_LAYERS} layers "
            f"(Lambda allows {MAX_LAYERS_PER_FUNCTION} per function and "
            f"{RESERVED_MIDDLEWARE_LAYERS} are reserved for node-middleware-python, "
            f"shared-utilities and Powertools), got {len(v)}: {v}"
        )
    seen: set[str] = set()
    for name in v:
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"layers entries must be non-empty layer names, got {name!r}")
        if name != name.strip():
            raise ValueError(f"layer name must not have surrounding whitespace: {name!r}")
        if name.startswith("arn:"):
            raise ValueError(
                f"layers must contain layer NAMES, not ARNs: {name!r}. An ARN carries an "
                "account, a region and a version, which differ per deployment; the platform "
                "resolves the name to an ARN at provision time."
            )
        if name in seen:
            raise ValueError(
                f"duplicate layer {name!r} — Lambda counts a repeated layer twice against "
                "the five-layer ceiling"
            )
        seen.add(name)
    return v


# ---------------------------------------------------------------------------
# API request models
# ---------------------------------------------------------------------------


def _check_compute_matches_pattern(pattern: Any, compute: Any) -> None:
    """``compute.type`` agrees with ``execution_pattern``."""
    expected = compute_type_for_pattern(str(getattr(pattern, "value", pattern)))
    actual = getattr(compute, "type", None)
    if expected is None and compute is not None:
        raise ValueError(f"execution_pattern {pattern} runs no node code; remove the compute block")
    if compute is not None and actual != expected:
        raise ValueError(
            f"compute.type {actual!r} does not match execution_pattern {pattern} "
            f"(expected {expected!r})"
        )


class ValidateNodeConfigRequest(BaseModel):
    """POST /v1/nodes/{nodeId}/validate request body.

    ``partial: true`` validates only the provided properties (skips
    required-completeness) — used when authoring partial presets.
    """

    version: str
    configuration: dict[str, Any]
    partial: bool = False


class CreateNodeRequest(BaseModel):
    """POST /v1/nodes request body."""

    # An authoring request mirrors the manifest; an unknown key here is the same
    # silent-no-op bug class R1 removes from files, so it is refused the same way.
    model_config = ConfigDict(extra="forbid")

    node_id: str
    version: str
    category: NodeCategory
    title: str
    description: str = ""
    icon: str = ""
    execution_pattern: ExecutionPattern
    #: Sizing in the words of the compute the node runs on.
    compute: NodeCompute | None = None
    max_retries: int = Field(default=0, ge=0, le=5)
    runtime: str = ""
    artifact_path: str = ""
    connections: NodeConnections = Field(default_factory=NodeConnections)
    #: Declared once. ``config_schema`` is *derived* from these by
    #: :func:`shared_utilities.parameters.generate_config_schema`; it is not a manifest key.
    parameters: list[Parameter] = Field(default_factory=list)
    iam_policy: IamPolicy | None = None
    tags: list[str] = Field(default_factory=list)

    @field_validator("node_id")
    @classmethod
    def validate_node_id(cls, v: str) -> str:
        return _validate_node_id(v)

    @field_validator("version")
    @classmethod
    def validate_version(cls, v: str) -> str:
        return _validate_semver(v)

    @field_validator("parameters")
    @classmethod
    def _cross_parameter_rules(cls, v: list[Parameter]) -> list[Parameter]:
        return validate_parameters(v)

    @model_validator(mode="after")
    def _compute_matches_pattern(self):  # noqa: ANN202
        _check_compute_matches_pattern(self.execution_pattern, self.compute)
        return self

    @property
    def config_schema(self) -> dict[str, Any]:
        """JSON Schema for the configuration — derived, never authored."""
        return generate_config_schema(self.parameters)

    @property
    def default_values(self) -> dict[str, Any]:
        return parameter_defaults(self.parameters)


class UpdateNodeRequest(BaseModel):
    """PATCH /v1/nodes/{nodeId} request body."""

    title: str | None = None
    description: str | None = None
    icon: str | None = None
    deprecated: bool | None = None
    deprecation_message: str | None = None
    tags: list[str] | None = None


class CreateNodeVersionRequest(BaseModel):
    """POST /v1/nodes/{nodeId}/versions request body."""

    model_config = ConfigDict(extra="forbid")

    version: str
    runtime: str = ""
    execution_pattern: ExecutionPattern = ExecutionPattern.LAMBDA
    compute: NodeCompute | None = None
    max_retries: int = Field(default=0, ge=0, le=5)
    artifact_path: str = ""
    connections: NodeConnections = Field(default_factory=NodeConnections)
    #: Declared once; ``config_schema`` is derived.
    parameters: list[Parameter] = Field(default_factory=list)
    iam_policy: IamPolicy | None = None
    migration_from: MigrationFrom | None = None
    promote: bool = True

    @field_validator("version")
    @classmethod
    def validate_version(cls, v: str) -> str:
        return _validate_semver(v)

    @field_validator("parameters")
    @classmethod
    def _cross_parameter_rules(cls, v: list[Parameter]) -> list[Parameter]:
        return validate_parameters(v)

    @model_validator(mode="after")
    def _compute_matches_pattern(self):  # noqa: ANN202
        _check_compute_matches_pattern(self.execution_pattern, self.compute)
        return self

    @property
    def config_schema(self) -> dict[str, Any]:
        return generate_config_schema(self.parameters)

    @property
    def default_values(self) -> dict[str, Any]:
        return parameter_defaults(self.parameters)


class CheckUpdatesRequest(BaseModel):
    """POST /v1/nodes/check-updates request body."""

    nodes: list[dict[str, str]]


# ---------------------------------------------------------------------------
# Domain entity models — InternalModel-based (Simple_Domain)
# ---------------------------------------------------------------------------


class NodeDefinition(InternalModel):
    """Summary record — latest version pointer.

    Stored and hydrated as pure snake_case via ``InternalModel``
    (``extra="ignore"`` drops ``PK``/``SK``/``GSI*``/``entity_type`` on
    ``model_validate``). Pure Python — NO AWS imports.
    """

    node_id: str
    category: str
    title: str
    #: The newest version's one-line summary.
    summary: str = ""
    description: str = ""
    #: Artifact-root README, markdown. Long-form docs; ``description`` is the label.
    readme_markdown: str = ""
    #: ``README.<locale>.md`` by locale; overlaid onto every version response.
    readme_translations: dict[str, str] = Field(default_factory=dict)
    #: The newest version's translations cut to what the list shows: ``title``,
    #: ``summary``, ``description`` and the ports' ``label`` and ``description``.
    summary_translations: dict[str, dict[str, str]] = Field(default_factory=dict)
    icon: str = ""
    latest_version: str = ""
    deprecated: bool = False
    deprecation_message: str | None = None
    execution_pattern: str = ""
    tags: list[str] = Field(default_factory=list)
    connections: dict | None = None
    updated_at: str = ""


class NodeVersion(InternalModel):
    """Full definition for a specific node version.

    Stored and hydrated as pure snake_case via ``InternalModel``. Pure
    Python — NO AWS imports.
    """

    node_id: str
    version: str
    runtime: str = ""
    category: str = ""
    title: str = ""
    summary: str = ""
    description: str = ""
    sections: list[dict] = Field(default_factory=list)
    #: ``{locale: {text path: string}}`` from the version's ``locales/*.json``.
    translations: dict[str, dict[str, str]] = Field(default_factory=dict)
    icon: str = ""
    execution_pattern: str = ""
    #: The manifest's ``compute`` block as stored (``None`` for a node that runs no
    #: node code). Resolved by :func:`shared_utilities.compute_sizing.resolve_compute`.
    compute: dict | None = None
    max_retries: int = 0
    artifact_path: str = ""
    connections: dict = Field(default_factory=dict)
    #: The declared parameters as stored; config_schema is the schema the
    #: seeder generated from them — kept on the row so presets and the canvas
    #: validate against exactly what was declared, without regenerating.
    parameters: list[dict] = Field(default_factory=list)
    config_schema: dict = Field(default_factory=dict)
    #: The asset contract as stored on the version item ({subject, accepts, …}).
    #: Read back so the API can tell the canvas which nodes resolve {{subject.*}}.
    #: Empty for an item that predates it = declares nothing.
    consumes: dict = Field(default_factory=dict)
    #: Prompt variables the node fills itself at run time:
    #: ``[{name, type, purpose}]``. The pipeline save check counts them as supplied
    #: and the canvas shows them as provided by the node.
    supplied_variables: list[dict] = Field(default_factory=list)
    #: The pipeline-state declaration as stored on the version item (manifest
    #: ``state``). Empty = the node keeps no state.
    state: dict = Field(default_factory=dict)

    @property
    def default_values(self) -> dict[str, Any]:
        """``{name: default}`` for stored parameters that declare one (the old ``default_values``)."""
        return {
            p["name"]: p["default"]
            for p in self.parameters
            if isinstance(p, dict) and p.get("default") is not None
        }

    iam_policy: dict | None = None
    migration_from: dict | None = None
    deprecated: bool = False
    #: Why the version is deprecated, and the version to use instead. Set by the
    #: catalog seeder from ``extensions/nodes/retired.yaml`` (a retired version calls
    #: an API that no longer exists); operational, never part of the content.
    deprecation_message: str | None = None
    replaced_by: str | None = None
    created_at: str = ""
    #: Provenance: from release.yaml at seed time. Governance is created_at/updated_at.
    released_at: str = ""
    release_notes: str = ""
    change_kind: str = ""
    breaking: bool = False
    # Replay/reuse identity — fixed at catalog seed time.
    code_package_digest: str = ""  # ``sha256:<hex>`` of the artifact; "" when no artifact
    allow_reuse: bool = False  # Derived: deterministic × execution_pattern
    deterministic: bool | None = None  # Explicit manifest declaration, persisted for audit
    # Map processor eligibility. ``write_scope`` is the
    # manifest's EXPLICIT concurrency-safety declaration
    # (read_only | item_isolated | aggregate_only | shared_resource);
    # undeclared ("") means shared_resource and the node is Map-INELIGIBLE.
    # ``map_compatible: false`` is an explicit opt-out; ``None`` = undeclared.
    write_scope: str = ""
    # Provenance contract declarations as stored (camelCase, from the manifest).
    lineage: dict[str, Any] | None = None
    map_compatible: bool | None = None


# ---------------------------------------------------------------------------
# Domain helper models
# ---------------------------------------------------------------------------


class ValidationError(BaseModel):
    """A single field-level validation error."""

    field: str
    message: str
    code: str


class ValidationResult(BaseModel):
    """Result of validating a node configuration against its JSON Schema."""

    valid: bool
    errors: list[ValidationError] = Field(default_factory=list)


@dataclass
class OutdatedNodeInfo:
    """Info about a node that has a newer version available or is deprecated.

    Deprecated nodes are always reported (even when on the latest version)
    so the canvas can render the non-blocking deprecation notice with the
    upgrade path: ``deprecation_message`` names the replacement
    where one exists and ``suggested_version`` is the migration target.
    """

    node_id: str
    current_version: str
    latest_version: str
    has_breaking_changes: bool = False
    deprecated: bool = False
    deprecation_message: str | None = None
    suggested_version: str | None = None


# ---------------------------------------------------------------------------
# Execution contract models
# ---------------------------------------------------------------------------


class NodeExecutionInput(BaseModel):
    """Input contract for node execution via middleware."""

    execution_id: str
    pipeline_id: str
    tenant_id: str
    node_id: str
    version: str
    config: dict[str, Any] = Field(default_factory=dict)
    inputs: dict[str, Any] = Field(default_factory=dict)


class NodeExecutionOutput(BaseModel):
    """Output contract for node execution via middleware."""

    status: NodeExecutionStatus
    output: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    error: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# Seeder input model
# ---------------------------------------------------------------------------


class NodeBuildAsset(SourceManifestModel):
    """One bring-your-own build asset declared under ``build.build_assets``."""

    name: str = Field(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    ssm_key: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9-]*$")
    description: str = ""


class NodeBuild(SourceManifestModel):
    """How this node version's artifact is produced.

    Present ⇒ the node has an artifact to build and the derived build set includes
    it. Absent ⇒ the node is buildless by declaration (EventBridge triggers,
    AgentCore hand-offs, task-token waits). ``execution_pattern`` does **not**
    decide this — ``task_token``, ``agentcore`` and ``human_approval`` each ship
    both built and unbuilt versions — so buildability is declared by the presence
    of this block and nothing else.

    ``source_path`` is relative to the version directory (``"src"`` or ``"."``),
    never repo-relative: a repo-relative path is how one version came to point at
    another version's sources.
    """

    #: Build branch the zip buildspec runs; keys ``node_runtimes.BUILD_*``.
    #: Defaults from the manifest's top-level ``runtime`` when omitted
    #: (``python3.13`` → ``python``). The runtime itself is declared once, at the
    #: top level — not repeated here.
    strategy: str | None = None
    architecture: Literal["arm64", "x86_64"] = "arm64"
    handler: str | None = None
    source_path: str = "src"
    #: ``zip`` (default) or ``container`` (image build; needs ``dockerfile``).
    packaging: Literal["zip", "container"] = "zip"
    dockerfile: str | None = None
    #: Bring-your-own files the image needs that the repository cannot carry (a
    #: licence-restricted installer). Each ``{name, ssm_key, description}`` is
    #: resolved by the image buildspec from
    #: ``{SSM_PREFIX}/pipeline-nodes/{node_id}/build-assets/{ssm_key}`` (an s3://
    #: URI the deploying customer published) into ``.build-assets/{node_id}/{name}``
    #: and handed to the Dockerfile as BUILD_ASSETS_DIR. Container builds only.
    build_assets: list[NodeBuildAsset] = Field(default_factory=list)

    @field_validator("source_path")
    @classmethod
    def _relative_only(cls, v: str) -> str:
        if v.startswith("/") or v.startswith("extensions/"):
            raise ValueError(
                "build.source_path must be relative to the version directory "
                f"(got {v!r}); repo-relative paths are how one version ends up "
                "pointing at another version's sources"
            )
        return v.strip("/") or "."

    @model_validator(mode="after")
    def _container_needs_dockerfile(self) -> NodeBuild:
        if self.packaging == "container" and not self.dockerfile:
            raise ValueError("build.packaging is 'container' but build.dockerfile is not set")
        if self.packaging == "zip" and self.dockerfile:
            raise ValueError("build.dockerfile is set but build.packaging is not 'container'")
        return self


class LineageDeclaration(SourceManifestModel):
    """Manifest ``lineage`` block — the provenance contract's node declarations.

    Keys are camelCase in the manifest (``outputPolicy``), matching the middleware
    readers in every runtime.

    ``outputPolicy``: ``auto`` (own model calls, else inputs' contributions one hop
    further), ``append`` (own and inputs'), ``pass_through`` (inputs' only), ``none``.
    ``produces``: the artefact kinds this node writes, documentary.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    output_policy: Literal["auto", "append", "pass_through", "none"] = Field(
        default="auto", alias="outputPolicy"
    )
    produces: list[
        Literal[
            "meta_version",
            "segment_version",
            "representation",
            "entity",
            "relationship_revision",
            "evidence_binding",
            "vector_set",
        ]
    ] = Field(default_factory=list)


class SuppliedVariable(SourceManifestModel):
    """One prompt variable a node supplies itself (``suppliedVariables``)."""

    name: str = Field(min_length=1, max_length=64)
    type: str = "text"
    purpose: str | None = None
    description: str = ""


#: A pipeline-state slot or document name (pipeline).
STATE_NAME_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"


class StateTriggerDeclaration(SourceManifestModel):
    """``state.trigger``: read the pipeline's compound-trigger rows. Read-only by IAM."""

    access: Literal["read"] = "read"


class StatePipelineSlot(SourceManifestModel):
    """One ``state.pipeline`` slot: a logical document name the pipeline maps.

    A pipeline maps a slot to a document with the node's ``state_documents``
    configuration (default: the slot name); two nodes that share a document map
    their slots to the same name.

    ``optional`` slots are used only when the pipeline keeps state: a pipeline
    without ``settings.state`` (or without its pipeline scope) may place the node,
    the compiler then leaves the slot out of the node's context, and the node runs
    without that memory. A required slot (the default) refuses such a pipeline
    (``PIPE_050``).
    """

    slot: str = Field(pattern=STATE_NAME_PATTERN)
    access: Literal["read", "read_write"]
    sensitive: bool = False
    optional: bool = False


class StateStepDeclaration(SourceManifestModel):
    """``state.step``: the node instance's private carry across runs.

    ``schema_version`` is the format of that carry: a row written under another
    version reads as absent, so a node that changes its carry bumps it.
    """

    access: Literal["read", "read_write"]
    schema_version: int = Field(default=1, ge=1)
    sensitive: bool = False


class StateExecutionDeclaration(SourceManifestModel):
    """``state.execution``: documents shared by the steps of one execution."""

    access: Literal["read", "read_write"]


class NodeStateDeclaration(SourceManifestModel):
    """Manifest ``state`` block: which pipeline-state scopes the node uses.

    The compiler bakes it into the node's context at deploy (so a manifest edited
    later cannot change a deployed pipeline); the middleware's ``ctx.state`` refuses
    any scope, slot or write the block does not declare, and the pipeline must
    enable every declared scope in ``settings.state`` (``PIPE_050``), except the
    pipeline scope when every ``state.pipeline`` slot is ``optional``. A node that
    declares state is never reused by step replay.
    """

    trigger: StateTriggerDeclaration | None = None
    pipeline: list[StatePipelineSlot] = Field(default_factory=list)
    step: StateStepDeclaration | None = None
    execution: StateExecutionDeclaration | None = None

    @model_validator(mode="after")
    def _slots_unique(self) -> NodeStateDeclaration:
        slots = [s.slot for s in self.pipeline]
        duplicates = sorted({s for s in slots if slots.count(s) > 1})
        if duplicates:
            raise ValueError(f"state.pipeline declares slot(s) more than once: {duplicates}")
        if not (self.trigger or self.pipeline or self.step or self.execution):
            raise ValueError("state declares no scope; omit the block instead")
        return self


class NodeSection(SourceManifestModel):
    """One optional-field group of the node settings panel."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    title: str = Field(min_length=1, max_length=32)


#: Translations of authored text: ``{locale: {text path: string}}``.
Translations = dict[str, dict[str, str]]


_LIST_TEXT_PATHS = re.compile(
    r"^(title|summary|description|connections\.(inputs|outputs)\.[^.]+\.(label|description))$"
)


def list_translations(translations: Translations) -> Translations:
    """A version's translations cut to what the node list shows.

    The palette, its hover card and Settings › Nodes print the title, the summary, the
    description and each port's label and description; everything else comes with the
    version a person opens.
    """
    return {
        locale: {path: text for path, text in entries.items() if _LIST_TEXT_PATHS.match(path)}
        for locale, entries in translations.items()
    }


class NodeVersionDefinition(SourceManifestModel):
    """Pydantic model for validating node-manifest.json files at seed time.

    A **source** model (``extra="forbid"``): an unknown key in
    ``node-manifest.json`` is a parse error naming the key, never a silent drop.
    The seeder-computed fields (``artifact_path``, ``code_package_digest``,
    ``allow_reuse``) are set by attribute assignment *after* parsing; a manifest
    that declares them is refused.
    """

    node_id: str
    version: str
    runtime: str
    category: NodeCategory
    title: str
    #: The one-line header summary (≤ 90 characters; G24). ``description`` is the More text.
    summary: str | None = None
    description: str = ""
    #: Ordered optional-field groups; absent, every optional field is in "Other options".
    sections: list[NodeSection] | None = None
    icon: str = ""
    execution_pattern: ExecutionPattern
    #: Sizing in the words of the compute the node runs on: one shape
    #: per ``compute.type``, which must agree with ``execution_pattern``.
    compute: NodeCompute | None = None
    max_retries: int = Field(default=0, ge=0, le=5)
    artifact_path: str = ""
    #: Present ⇒ this version has an artifact and is in the derived build set.
    build: NodeBuild | None = None
    connections: NodeConnections = Field(default_factory=NodeConnections)
    #: Declared once. ``config_schema`` is *derived* from these by
    #: :func:`shared_utilities.parameters.generate_config_schema`; it is not a manifest key.
    parameters: list[Parameter] = Field(default_factory=list)
    iam_policy: IamPolicy | None = None
    migration_from: MigrationFrom | None = None
    tags: list[str] = Field(default_factory=list)
    # Explicit manifest declaration of determinism.
    # Absent (None) means "not declared deterministic" → allow_reuse=false.
    deterministic: bool | None = None
    # Map processor eligibility — manifest-declared.
    # write_scope: read_only | item_isolated | aggregate_only |
    # shared_resource; undeclared ("") = shared_resource = Map-ineligible.
    write_scope: str = ""
    map_compatible: bool | None = None
    #: The extra service identity a pipeline holding this node acts with
    #: (live-source). ``live-source-node`` is the only
    #: value: the pipeline provisioner tags the pipeline's role so the authorizer
    #: binds it to ``live-source-node`` beside ``pipeline-node``. Declared only on
    #: platform-shipped manifests; the catalog API's request models do not take it.
    service_identity: Literal["live-source-node"] | None = None
    # Provenance contract (contracts/events/provenance.defs.schema.json): how this
    # node's output carries generation contributions along the run, and what kinds
    # of artefact it produces. The middleware reads it at cold start from the
    # shipped manifest; validated here so a bad value is a release finding, not a
    # runtime surprise (the middleware treats an unknown policy as ``auto``).
    lineage: LineageDeclaration | None = None
    # Layer names this node needs attached. NAMES, never
    # ARNs: an ARN carries an account, a region and a version — three things that
    # differ per deployment and would make a manifest unportable. Resolution happens
    # at provision time against
    # ``/{prefix}/{env}/layers/{name}/python{ver}/{arch}/arn``.
    #
    # Only SHAPE is validated here. Membership in the platform allowlist is checked
    # by the SEEDER, because the allowlist lives in ``infra/constants/`` — a CDK
    # package that is not deployed with this Lambda, so importing it would fail at
    # runtime quite apart from crossing the domain/infra boundary. The seeder reads
    # the allowlist from SSM instead.
    layers: list[str] = Field(default_factory=list)
    #: What this node needs from, and writes back onto, the run's subject asset.
    #: See :mod:`domain.asset_contract`. Declared here so the middleware can resolve a
    #: subject on the node's behalf, a deploy can refuse a graph whose entry node needs
    #: an asset no trigger can supply, and an authoring UI can explain why a pipeline
    #: is not runnable on a given asset. Defaults leave a node asset-agnostic.
    consumes: NodeConsumes = Field(default_factory=NodeConsumes)
    produces: NodeProduces | None = None
    #: Prompt variables the node fills itself when it runs a prompt, so an author never maps them and the save check never asks for them.
    supplied_variables: list[SuppliedVariable] = Field(default_factory=list)
    #: Pipeline-state scopes the node reads or writes (``ctx.state``). See
    #: :class:`NodeStateDeclaration`. Absent on every node that keeps no state.
    state: NodeStateDeclaration | None = None
    # Seeder-computed replay/reuse identity. NEVER read from manifest JSON —
    # the seeder strips and re-stamps these (like ``artifact_path``).
    code_package_digest: str = ""
    allow_reuse: bool = False
    #: Artifact-root README.md, read by the seeder from ``extensions/nodes/<id>/README.md``
    #: and stored on the NODE# summary item; never declared in the manifest.
    readme_markdown: str = ""
    #: ``README.<locale>.md`` beside it, by locale; stored on the NODE# item.
    readme_translations: dict[str, str] = Field(default_factory=dict)
    #: The version directory's ``locales/<locale>.json``, read by the seeder.
    translations: Translations = Field(default_factory=dict)
    #: Provenance — from the version directory's release.yaml, stamped by the
    #: seeder; never declared in node-manifest.json. ``released_at`` is the API-boundary
    #: widening ``YYYY-MM-DDT00:00:00Z``.
    released_at: str = ""
    release_notes: str = ""
    change_kind: str = ""
    breaking: bool = False

    _SEEDER_COMPUTED: ClassVar[frozenset[str]] = frozenset(
        {
            "artifact_path",
            "code_package_digest",
            "allow_reuse",
            "readme_markdown",
            "readme_translations",
            "translations",
            "released_at",
            "release_notes",
            "change_kind",
            "breaking",
        }
    )

    @model_validator(mode="before")
    @classmethod
    def _refuse_seeder_computed_keys(cls, data: Any) -> Any:
        if isinstance(data, dict):
            declared = sorted(cls._SEEDER_COMPUTED & data.keys())
            if declared:
                raise ValueError(
                    f"seeder-computed key(s) {declared} must not be declared in node-manifest.json"
                )
        return data

    @field_validator("layers")
    @classmethod
    def validate_layers(cls, v: list[str]) -> list[str]:
        return _validate_layer_names(v)

    @field_validator("node_id")
    @classmethod
    def validate_node_id(cls, v: str) -> str:
        return _validate_node_id(v)

    @field_validator("version")
    @classmethod
    def validate_version(cls, v: str) -> str:
        return _validate_semver(v)

    @field_validator("parameters")
    @classmethod
    def _cross_parameter_rules(cls, v: list[Parameter]) -> list[Parameter]:
        return validate_parameters(v)

    @model_validator(mode="after")
    def _compute_matches_pattern(self):  # noqa: ANN202
        _check_compute_matches_pattern(self.execution_pattern, self.compute)
        return self

    @property
    def config_schema(self) -> dict[str, Any]:
        """JSON Schema for the configuration — derived, never authored."""
        return generate_config_schema(self.parameters)

    @property
    def default_values(self) -> dict[str, Any]:
        return parameter_defaults(self.parameters)
