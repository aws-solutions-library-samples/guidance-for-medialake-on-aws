"""Parameters — declared once, rendered as a form and validated as a schema.

The platform's one parameter language. Node manifests declare their settings with it,
and so do connector templates (``parameters`` / ``source_parameters``), which is why it
lives in the shared layer rather than in either service: a form renderer and a
validator that understand one of them understand both.

Before this module a node declared each parameter up to three times: ``fields``
(UI form metadata, ``list[dict[str, Any]]`` — unvalidated), ``config_schema``
(hand-written JSON Schema) and ``default_values``. Fifteen manifests disagreed
between the first two, and thirty distinct keys had grown, including three
duplicate spellings of one concept. ``parameters`` replaces all three;
:func:`generate_config_schema` derives the JSON Schema, so form and validation
cannot disagree.

``input_mode`` is the concept the old split could not express. "Absent from
``fields`` but present in ``config_schema``" was doing duty for two different
things — a hidden operator knob and a payload-wired input. Each parameter now
says which it is:

- ``config``  — the operator sets it in the settings form (the default)
- ``wired``   — arrives on the payload / via an expression; never a form control
- ``either``  — has a form control *and* may be wired

Every parameter, whatever its mode, is part of the configuration contract and so
appears in the generated schema.

Snake_case throughout, matching every other manifest key. The API layer
camelCases on the wire as it does for everything else.

"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, field_validator, model_serializer, model_validator

from shared_utilities.models import SourceManifestModel
from shared_utilities.node_conditions import ConditionField, Derived, ModelCapability

__all__ = [
    "DecidesFailure",
    "InputMode",
    "Parameter",
    "ParameterOption",
    "ParameterType",
    "VisibleWhen",
    "generate_config_schema",
    "iter_parameters",
    "parameter_defaults",
    "validate_parameters",
]


class ParameterType(StrEnum):
    """The closed set of parameter types.

    Synonyms collapsed (``string``→``text``, ``checkbox``→``boolean``,
    ``integer``→``number`` + ``integer: true``). Reference kinds are distinct
    because the canvas renders each with its own picker.
    """

    TEXT = "text"
    TEXTAREA = "textarea"
    NUMBER = "number"
    SLIDER = "slider"
    BOOLEAN = "boolean"
    SELECT = "select"
    MULTISELECT = "multiselect"
    JSON = "json"
    ARRAY = "array"
    KEYVALUE = "keyvalue"
    #: Slot values for the selected prompt; rows come from the prompt (main, prompt slots).
    PROMPT_SLOTS = "prompt_slots"
    GROUP = "group"
    CODE = "code"
    COLOR = "color"
    FILE = "file"
    VARIABLE = "variable"
    MODEL_REFERENCE = "model_reference"
    PROMPT_REFERENCE = "prompt_reference"
    AGENT_REFERENCE = "agent_reference"
    INTEGRATION_REFERENCE = "integration_reference"
    REPRESENTATION_TYPE = "representation_type"
    CANVAS_NODE_REFERENCE = "canvas_node_reference"
    CONDITIONAL_BRANCH_RULES = "conditional_branch_rules"


class InputMode(StrEnum):
    CONFIG = "config"
    WIRED = "wired"
    EITHER = "either"


#: Types whose JSON value is a string.
_STRING_TYPES = frozenset(
    {
        ParameterType.TEXT,
        ParameterType.TEXTAREA,
        ParameterType.CODE,
        ParameterType.COLOR,
        ParameterType.FILE,
        ParameterType.VARIABLE,
        ParameterType.SELECT,
        ParameterType.MODEL_REFERENCE,
        ParameterType.PROMPT_REFERENCE,
        ParameterType.AGENT_REFERENCE,
        ParameterType.INTEGRATION_REFERENCE,
        ParameterType.REPRESENTATION_TYPE,
        ParameterType.CANVAS_NODE_REFERENCE,
    }
)
_NUMERIC_TYPES = frozenset({ParameterType.NUMBER, ParameterType.SLIDER})
#: Types whose value shape is too rich for scalar keys; ``schema`` carries it.
_SCHEMA_TYPES = frozenset(
    {
        ParameterType.JSON,
        ParameterType.ARRAY,
        ParameterType.KEYVALUE,
        ParameterType.PROMPT_SLOTS,
        ParameterType.CONDITIONAL_BRANCH_RULES,
    }
)


class ParameterOption(SourceManifestModel):
    value: str | int | float | bool
    label: str
    description: str | None = None


class VisibleWhen(SourceManifestModel):
    """Show this parameter only when sibling ``field``'s value matches.

    ``equals``: one value, strictly equal. ``in``: any of several values (a field that
    applies to two modes). Exactly one of the two.
    """

    field: str
    equals: str | int | float | bool | None = None
    in_: list[str | int | float | bool] | None = Field(
        default=None, validation_alias="in", serialization_alias="in"
    )

    @model_serializer(mode="wrap")
    def _dump_as_in(self, handler):  # pydantic wrap serializer
        """Always write ``in`` (``in_`` is only the Python name), and never a null half."""
        data = handler(self)
        if "in_" in data:
            data["in"] = data.pop("in_")
        return {k: v for k, v in data.items() if v is not None}

    @model_validator(mode="after")
    def _one_condition(self) -> VisibleWhen:
        if (self.equals is None) == (self.in_ is None):
            raise ValueError("visible_when needs exactly one of 'equals' or 'in'")
        if self.in_ is not None and not self.in_:
            raise ValueError("visible_when.in needs at least one value")
        return self


class DecidesFailure(SourceManifestModel):
    """The sentence for each value of a boolean that changes whether the step fails.

    Settings > If it fails shows it. Presentation only: no
    service reads it, so it holds text and no condition.
    """

    when_true: str = Field(min_length=1)
    when_false: str = Field(min_length=1)


class Parameter(SourceManifestModel):
    """One declared parameter. See module docstring."""

    name: str = Field(min_length=1, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    type: ParameterType
    label: str
    description: str = ""
    input_mode: InputMode = InputMode.CONFIG
    required: bool = False
    default: Any | None = None
    placeholder: str | None = None
    #: Render on the node face as a compact chip. Config panel otherwise.
    face: bool = False
    visible_when: VisibleWhen | None = None

    # --- the node settings panel ------------------------------
    #: The one help line under the control (≤ 90 characters; G24). ``description``
    #: becomes the longer text behind More.
    help: str | None = None
    #: The declared ``sections[].id`` an optional parameter sits in (top level only).
    section: str | None = None
    #: Required while this condition holds (never with ``required: true``).
    required_when: ConditionField | None = None
    #: While false, the parameter is a read-only "Not used" fact, not hidden.
    applies_when: ConditionField | None = None
    #: The reason the "Not used" fact gives; only with ``applies_when``.
    not_applicable_reason: str | None = None
    #: The value is computed from the configuration, never chosen (top level only).
    derived: Derived | None = None
    #: Bound to a capability of the model a sibling ``model_reference`` selects.
    model_capability: ModelCapability | None = None
    #: This boolean changes whether the step fails (top level only).
    decides_failure: DecidesFailure | None = None
    #: A ``config`` parameter may still be overridden by an expression; ``wired``
    #: ones always are. ``nullable`` widens the schema type with ``null``.
    nullable: bool = False

    # --- select / multiselect ------------------------------------------------
    options: list[ParameterOption] | None = None
    #: ``api:/route?…`` or ``dynamic:<key>`` — options fetched at edit time.
    options_source: str | None = None
    #: Sibling whose value scopes ``options_source`` (cascading selects).
    depends_on: str | None = None

    # --- number / slider -----------------------------------------------------
    integer: bool = False
    min: float | None = None
    max: float | None = None
    exclusive_min: bool = False
    step: float | None = None

    # --- text ----------------------------------------------------------------
    min_length: int | None = Field(default=None, ge=0)
    max_length: int | None = Field(default=None, ge=0)
    pattern: str | None = None
    format: str | None = None

    # --- multiselect / array -------------------------------------------------
    min_items: int | None = Field(default=None, ge=0)
    max_items: int | None = Field(default=None, ge=0)
    unique_items: bool = False
    #: Item type for ``array`` (a scalar type name) — or use ``schema`` for rich items.
    items: Literal["text", "number", "integer", "boolean", "object"] | None = None

    # --- group ---------------------------------------------------------------
    children: list[Parameter] | None = None
    #: A repeatable group (an array of objects) rather than a single object.
    array: bool = False

    # --- rich value types ----------------------------------------------------
    #: Verbatim JSON Schema for the *value*, when the derived schema is not the
    #: whole truth: a ``json`` parameter with known structure, a reference whose
    #: value is ``{kind, aliasId}``, a text control whose value is really an
    #: array. When present it replaces the derived value schema (``description``
    #: and ``default`` are still layered on). The form still renders by ``type``.
    value_schema: dict[str, Any] | None = None
    #: A ``select``/``multiselect`` whose options are the complete set: the schema
    #: gets an ``enum``. ``false`` when options are suggestions and other values
    #: (custom purposes, expressions) are legitimate.
    options_strict: bool = True
    #: The value may also be a ``{{…}}`` expression string; the schema type is
    #: widened with ``"string"`` so a wired reference validates.
    allow_expression: bool = False

    # --- reference kinds -----------------------------------------------------
    #: Which service resolves a reference (``models-service``, ``prompts-service``…).
    source: str | None = None
    capability: str | None = None
    allow_direct: bool | None = None
    provider: str | None = None
    integration_type: str | None = None
    #: ``integration_reference`` only (node-credentials): the hosts the bound key may
    #: be sent to. The deploy step grants the node its secret only when this is set,
    #: and ``ctx.external_http`` refuses a request with the key to any other host.
    hosts: list[str] | None = None
    #: ``integration_reference`` only: the integration auth methods the node accepts.
    auth_methods: list[str] | None = None
    #: Where a user obtains the credential; shown beside the integration picker.
    help_url: str | None = None
    #: ``integration_reference`` only: the credential is consumed inside the node (a
    #: signing key, a salt) and never sent to any host, so ``hosts`` is empty by nature.
    #: Without this an empty ``hosts`` is a refused deploy, because a key with nowhere
    #: to go is normally a manifest mistake.
    local_only: bool | None = None
    #: ``integration_reference`` only: ``node_type`` means the INTEGRATION decides where
    #: the credential may go (its optional ``allowed_hosts``, or any host), and only an
    #: integration classified for this node type may be bound. For a node whose host is
    #: the pipeline author's choice (``http-request``). Declares no ``hosts``.
    credential_scope: Literal["node_type"] | None = None

    # --- code ----------------------------------------------------------------
    language: str | None = None

    @model_validator(mode="after")
    def _shape_by_type(self) -> Parameter:
        t = self.type
        if t is ParameterType.GROUP:
            if not self.children:
                raise ValueError(f"parameter {self.name!r}: a group needs children")
        elif self.children:
            raise ValueError(f"parameter {self.name!r}: only a group has children")
        if (
            t in (ParameterType.SELECT, ParameterType.MULTISELECT)
            and not self.options
            and not self.options_source
        ):
            raise ValueError(f"parameter {self.name!r}: {t.value} needs options or options_source")
        if t is ParameterType.SLIDER and (self.min is None or self.max is None):
            raise ValueError(f"parameter {self.name!r}: slider needs min and max")
        if self.integer and t not in _NUMERIC_TYPES:
            raise ValueError(f"parameter {self.name!r}: integer applies to number/slider only")
        if self.array and t is not ParameterType.GROUP:
            raise ValueError(f"parameter {self.name!r}: array applies to group only")
        if (
            self.hosts or self.auth_methods or self.local_only or self.credential_scope
        ) and t is not ParameterType.INTEGRATION_REFERENCE:
            raise ValueError(
                f"parameter {self.name!r}: hosts/auth_methods/local_only/credential_scope "
                "apply to integration_reference only"
            )
        if self.decides_failure is not None and t is not ParameterType.BOOLEAN:
            raise ValueError(f"parameter {self.name!r}: decides_failure applies to boolean only")
        if self.required and self.required_when is not None:
            raise ValueError(
                f"parameter {self.name!r}: required_when cannot be combined with required: true"
            )
        if self.not_applicable_reason is not None and self.applies_when is None:
            raise ValueError(f"parameter {self.name!r}: not_applicable_reason needs applies_when")
        for child in self.children or []:
            top_only = [
                key
                for key in ("section", "derived", "model_capability", "decides_failure")
                if getattr(child, key) is not None
            ]
            if top_only:
                raise ValueError(
                    f"parameter {self.name}.{child.name}: {', '.join(top_only)} "
                    "apply to top-level parameters only"
                )
        if self.local_only and self.hosts:
            raise ValueError(f"parameter {self.name!r}: a local_only credential declares no hosts")
        if self.credential_scope and (self.hosts or self.local_only):
            raise ValueError(
                f"parameter {self.name!r}: a node_type-scoped credential takes its hosts "
                "from the integration, so it declares neither hosts nor local_only"
            )
        return self

    @field_validator("children")
    @classmethod
    def _unique_child_names(cls, v: list[Parameter] | None) -> list[Parameter] | None:
        if v:
            _assert_unique_names(v, where="group")
        return v


def _assert_unique_names(params: list[Parameter], *, where: str) -> None:
    seen: set[str] = set()
    for p in params:
        if p.name in seen:
            raise ValueError(f"duplicate parameter name {p.name!r} in {where}")
        seen.add(p.name)


def validate_parameters(params: list[Parameter]) -> list[Parameter]:
    """Cross-parameter rules: unique names; visible_when / depends_on name a sibling."""
    _assert_unique_names(params, where="parameters")
    names = {p.name for p in params}
    for p in params:
        if p.visible_when is not None and p.visible_when.field not in names:
            raise ValueError(
                f"parameter {p.name!r}: visible_when.field {p.visible_when.field!r} "
                "is not a sibling"
            )
        if p.depends_on is not None and p.depends_on not in names:
            raise ValueError(f"parameter {p.name!r}: depends_on {p.depends_on!r} is not a sibling")
    return params


def iter_parameters(params: list[Parameter]) -> Any:
    """Depth-first over parameters and group children."""
    for p in params:
        yield p
        if p.children:
            yield from iter_parameters(p.children)


def parameter_defaults(params: list[Parameter]) -> dict[str, Any]:
    """``{name: default}`` for each top-level parameter with a default (was ``default_values``)."""
    return {p.name: p.default for p in params if p.default is not None}


# ---------------------------------------------------------------------------
# JSON Schema generation
# ---------------------------------------------------------------------------


def _with_null(schema: dict[str, Any], nullable: bool) -> dict[str, Any]:
    if not nullable:
        return schema
    t = schema.get("type")
    if isinstance(t, str):
        schema["type"] = [t, "null"]
    elif isinstance(t, list) and "null" not in t:
        schema["type"] = [*t, "null"]
    return schema


def _numeric(p: Parameter) -> dict[str, Any]:
    s: dict[str, Any] = {"type": "integer" if p.integer else "number"}
    if p.min is not None:
        s["exclusiveMinimum" if p.exclusive_min else "minimum"] = (
            int(p.min) if p.integer and p.min == int(p.min) else p.min
        )
    if p.max is not None:
        s["maximum"] = int(p.max) if p.integer and p.max == int(p.max) else p.max
    return s


def _string(p: Parameter) -> dict[str, Any]:
    s: dict[str, Any] = {"type": "string"}
    if p.min_length is not None:
        s["minLength"] = p.min_length
    if p.max_length is not None:
        s["maxLength"] = p.max_length
    if p.pattern:
        s["pattern"] = p.pattern
    if p.format:
        s["format"] = p.format
    if p.type is ParameterType.SELECT and p.options and p.options_strict and not p.options_source:
        s["enum"] = [o.value for o in p.options]
    return s


def _array_of(items: dict[str, Any], p: Parameter) -> dict[str, Any]:
    s: dict[str, Any] = {"type": "array", "items": items}
    if p.min_items is not None:
        s["minItems"] = p.min_items
    if p.max_items is not None:
        s["maxItems"] = p.max_items
    if p.unique_items:
        s["uniqueItems"] = True
    return s


_ITEM_SCHEMAS: dict[str, dict[str, Any]] = {
    "text": {"type": "string"},
    "number": {"type": "number"},
    "integer": {"type": "integer"},
    "boolean": {"type": "boolean"},
    "object": {"type": "object"},
}


def _widen(schema: dict[str, Any], extra: str) -> dict[str, Any]:
    t = schema.get("type")
    if isinstance(t, str) and t != extra:
        schema["type"] = [t, extra]
    elif isinstance(t, list) and extra not in t:
        schema["type"] = [*t, extra]
    return schema


def _value_schema(p: Parameter) -> dict[str, Any]:
    t = p.type
    if p.value_schema is not None:
        s = dict(p.value_schema)
        return _with_null(s, p.nullable)
    if t in _NUMERIC_TYPES:
        s = _numeric(p)
    elif t is ParameterType.BOOLEAN:
        s = {"type": "boolean"}
    elif t is ParameterType.MULTISELECT:
        item: dict[str, Any] = {"type": "string"}
        if p.options and p.options_strict and not p.options_source:
            item["enum"] = [o.value for o in p.options]
        s = _array_of(item, p)
    elif t is ParameterType.GROUP:
        assert p.children is not None
        props = {c.name: _property_schema(c) for c in p.children}
        req = [c.name for c in p.children if c.required]
        obj: dict[str, Any] = {"type": "object", "properties": props}
        if req:
            obj["required"] = req
        s = _array_of(obj, p) if p.array else obj
    elif t in _SCHEMA_TYPES:
        if p.value_schema is not None:
            s = dict(p.value_schema)
        elif t is ParameterType.ARRAY:
            s = _array_of(_ITEM_SCHEMAS[p.items or "text"], p)
        elif t is ParameterType.KEYVALUE:
            s = {"type": "object"}
        else:
            s = {"type": "object"}
    elif t in _STRING_TYPES:
        s = _string(p)
    else:  # pragma: no cover — every ParameterType is handled above
        raise AssertionError(t)
    s = _with_null(s, p.nullable)
    if p.allow_expression:
        s = _widen(s, "string")
    return s


def _property_schema(p: Parameter) -> dict[str, Any]:
    s = _value_schema(p)
    if p.description:
        s.setdefault("description", p.description)
    if p.default is not None:
        s["default"] = p.default
    return s


def generate_config_schema(params: list[Parameter]) -> dict[str, Any]:
    """The JSON Schema for a node's configuration, derived from ``parameters``.

    Every parameter is a property (``wired`` ones included — they are part of the
    configuration contract even though the form does not render them). A
    parameter is in ``required`` when it says so.
    """
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {p.name: _property_schema(p) for p in params},
    }
    required = [p.name for p in params if p.required]
    if required:
        schema["required"] = required
    return schema
